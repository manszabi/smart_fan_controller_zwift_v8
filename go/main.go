package main

import (
	"bufio"
	"context"
	"flag"
	"fmt"
	"io"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"
	bt "tinygo.org/x/bluetooth"
)

type options struct {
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
	flag.Parse()
	if flag.NArg() != 0 {
		return fmt.Errorf("ismeretlen paraméter")
	}
	if o.file == "" {
		o.file = "settings.json"
		if _, e := os.Stat(o.file); os.IsNotExist(e) {
			if path, e := os.Executable(); e == nil {
				o.file = filepath.Join(filepath.Dir(path), o.file)
			}
		}
	}
	raw := defaults
	if !o.demo {
		var err error
		raw, err = os.ReadFile(o.file)
		if err != nil {
			return fmt.Errorf("másold a settings.example.json fájlt settings.json néven: %w", err)
		}
	} else {
		o.dry = true
	}
	c, err := parseSettings(raw)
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
	if c.Global.Logging && !o.demo {
		dir := c.Global.Directory
		if dir == "" {
			dir = "logs"
		}
		if !filepath.IsAbs(dir) {
			dir = filepath.Join(filepath.Dir(o.file), dir)
		}
		os.MkdirAll(dir, 0700)
		file, e := os.OpenFile(filepath.Join(dir, "smart-fan-go.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
		if e == nil {
			defer file.Close()
			log.SetOutput(io.MultiWriter(os.Stdout, file))
			log.SetFlags(log.LstdFlags)
		} else {
			log.Println("Naplófájl nem nyitható meg")
		}
	}
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt)
	defer cancel()
	commands := make(chan int, 32)
	data := make(chan Reading, 64)
	view := make(chan Display, 1)
	sources := make(chan error, 1)
	if !o.demo {
		if runtime.GOOS != "windows" && c.uses("antplus") {
			return fmt.Errorf("a Go ANT+ USB illesztő Windowsra készült")
		}
		if !o.dry || c.uses("ble") {
			if err := bt.DefaultAdapter.Enable(); err != nil {
				return err
			}
		}
		if c.uses("zwiftudp") {
			go func() { sources <- zwift(ctx, &c, o.udp, data) }()
		}
		if c.uses("antplus") {
			go ant(ctx, &c, data)
		}
		for i, s := range c.Sensors {
			if s.Source == "ble" {
				go bleSensor(ctx, s, i, data)
			}
		}
	}
	desktop(ctx, &c, o, view, commands)
	go console(commands)
	f := fanState{changed: make(chan struct{}, 1)}
	var done chan error
	if o.dry {
		log.Println("SZIMULÁCIÓ • A ventilátor nem kap parancsot.")
	} else {
		done = make(chan error, 1)
		go func() { done <- f.run(ctx, &c) }()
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
		case err = <-sources:
			break loop
		case e := <-done:
			return e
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
		if d != prev {
			if d.Level != prev.Level {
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
		case <-time.After(sec(6*c.Fan.Command + 5)):
			return fmt.Errorf("BLE leállítási időtúllépés. Ellenőrizd a ventilátort")
		}
	}
	return err
}
