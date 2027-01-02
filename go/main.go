package main

import (
	"bufio"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type options struct {
	worker                          bool
	file                            string
	demo, dry, headless, udp, check bool
}

const quit = -2

func console(out chan<- int) {
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		cmd := strings.TrimSpace(s.Text())
		switch cmd {
		case "a", "auto":
			out <- missing
		case "q", "quit":
			out <- quit
			return
		case "0", "1", "2", "3":
			n, _ := strconv.Atoi(cmd)
			out <- n
		}
	}
}
func value(n int) string {
	if n < 0 {
		return "--"
	}
	return strconv.Itoa(n)
}
func status(d Display, dry bool) (string, string) {
	mode, ble := "AUTO", "BLE ..."
	if d.Manual {
		mode = "KÉZI"
	} else if d.Holding {
		mode = "JELKIESÉS"
	}
	if dry {
		ble = "TESZT"
	} else if d.PinFailed {
		ble = "PIN FAIL"
	} else if d.Connected {
		ble = "BLE OK"
	}
	return mode, ble
}
func (d Display) print(dry bool) {
	mode, ble := status(d, dry)
	timer := ""
	if d.Countdown > 0 {
		timer = fmt.Sprintf("%d s", d.Countdown)
	}
	log.Printf("%s W | %s bpm | LEVEL:%d | %s | %s %s", value(d.Power), value(d.HR), d.Level, mode, ble, timer)
}
func main() {
	log.SetFlags(0)
	log.SetOutput(os.Stdout)
	if err := run(); err != nil {
		fmt.Println("Hiba •", err)
		if errors.Is(err, transient) {
			os.Exit(75)
		}
		if errors.Is(err, context.Canceled) {
			os.Exit(130)
		}
		os.Exit(1)
	}
}
func run() error {
	var o options
	flag.StringVar(&o.file, "settings", "", "JSON fájl")
	flag.BoolVar(&o.demo, "demo", false, "szimuláció, eszközök nélkül")
	flag.BoolVar(&o.dry, "dry-run", false, "ventilátor nélkül")
	flag.BoolVar(&o.headless, "headless", false, "HUD nélkül")
	flag.BoolVar(&o.udp, "udp-only", false, "Zwift API helyett UDP")
	flag.BoolVar(&o.check, "check", false, "beállítások ellenőrzése")
	flag.BoolVar(&o.worker, "zwift-helper", false, "Zwift segédprogram")
	flag.Parse()
	if flag.NArg() != 0 {
		return fmt.Errorf("ismeretlen paraméter")
	}
	if o.file == "" {
		path, err := os.Executable()
		if err != nil {
			return err
		}
		o.file = filepath.Join(filepath.Dir(path), "settings.json")
	}
	var c Config
	var err error
	if o.demo {
		o.dry = true
		c, err = parseSettings(defaults)
	} else {
		c, err = loadSettings(o.file, o.check)
	}
	if err != nil {
		return err
	}
	if o.check {
		log.Println("A beállítások érvényesek.")
		return nil
	}
	if o.demo {
		c.Global.Cooldown = 4
	}
	if o.worker && c.API.Separate {
		workerConsole()
	}
	if c.Global.Logging && !o.demo {
		dir := c.Global.Directory
		if dir == "" {
			dir = "."
		}
		if !filepath.IsAbs(dir) {
			dir = filepath.Join(filepath.Dir(o.file), dir)
		}
		os.MkdirAll(dir, 0700)
		name := "smart_fan_controller.log"
		if o.worker {
			name = "zwift_api_polling.log"
		}
		file, e := os.OpenFile(filepath.Join(dir, name), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
		if e == nil {
			defer file.Close()
			log.SetOutput(io.MultiWriter(os.Stdout, file))
			log.SetFlags(log.LstdFlags)
		} else {
			log.Println("Naplófájl nem nyitható meg")
		}
	}
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	if o.worker {
		return helper(ctx, &c, o.file)
	}
	defer consoleClose(cancel)()
	commands := make(chan int, 32)
	data := make(chan Reading, 100)
	view := make(chan Display, 1)
	sources := make(chan error, 1)
	if !o.demo {
		if c.uses("zwiftudp") {
			go func() { sources <- udp(ctx, &c, o, data) }()
		}
		if c.uses("antplus") {
			go ant(ctx, &c, data)
		}
	}
	hudDone := desktop(ctx, &c, o, view, commands)
	go console(commands)
	f := fanState{changed: make(chan struct{}, 1)}
	f.want.Store(missing)
	var done chan error
	if o.dry {
		log.Println("SZIMULÁCIÓ • A ventilátor nem kap parancsot.")
	}
	if !o.dry || !o.demo && c.uses("ble") {
		done = make(chan error, 1)
		go func() { done <- f.bluetooth(ctx, &c, o.dry, data) }()
	}
	ctrl := controller{cfg: &c}
	tick := time.NewTicker(200 * time.Millisecond)
	defer tick.Stop()
	start := time.Now()
	next := 0
	prev := Display{Level: missing}
	log.Println("Smart Fan • Go | 0–3 kézi fokozat | auto | q kilépés (+ Enter)")
loop:
	for {
		r := empty
		select {
		case <-ctx.Done():
			break loop
		case e := <-sources:
			if e != nil {
				log.Println("Adatforrás •", e)
			}
		case e := <-done:
			done = nil
			if e != nil {
				log.Println("BLE ventilátor •", e)
			}
		case cmd := <-commands:
			if cmd == quit {
				break loop
			}
			ctrl.command(cmd)
		case r = <-data:
		case <-tick.C:
			t := int(time.Since(start).Seconds())
			if o.demo && t >= next {
				r = []Reading{{0, 55}, {85, 100}, {155, 138}, {270, 163}, {110, 101}, {0, 50}}[t/5%6]
				next = t + 1
			}
		}
		d := ctrl.step(time.Since(start).Seconds(), r)
		d.Connected = f.connected.Load()
		d.Writes = f.writes.Load()
		d.PinFailed = f.pinFailed.Load()
		if d != prev {
			if d.Decided && (!prev.Decided || d.Level != prev.Level) {
				f.want.Store(int32(d.Level))
				select {
				case f.changed <- struct{}{}:
				default:
				}
			}
			select {
			case <-view:
			default:
			}
			view <- d
			d.print(o.dry)
			prev = d
		}
	}
	cancel()
	if done != nil {
		select {
		case e := <-done:
			if e != nil {
				return e
			}
		case <-time.After(sec(5)):
			return fmt.Errorf("BLE leállítási időtúllépés. Ellenőrizd a ventilátort")
		}
	}
	select {
	case <-hudDone:
	case <-time.After(sec(1)):
		log.Println("HUD leállítási időtúllépés")
	}
	return err
}
