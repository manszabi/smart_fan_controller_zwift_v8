package main

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"log"
	"sync/atomic"
	"time"
	bt "tinygo.org/x/bluetooth"
)

var scanGate = make(chan struct{}, 1)
var rejected = errors.New("hibás vagy hiányzó BLE PIN")
var locked = errors.New("BLE zárolás, várakozás 60 s")

func scan(ctx context.Context, name string, service bt.UUID, limit int) (bt.Address, error) {
	select {
	case scanGate <- struct{}{}:
	case <-ctx.Done():
		return bt.Address{}, ctx.Err()
	}
	defer func() { <-scanGate }()
	found := make(chan bt.Address, 1)
	done := make(chan error, 1)
	a := bt.DefaultAdapter
	go func() {
		done <- a.Scan(func(_ *bt.Adapter, r bt.ScanResult) {
			if (name != "" && name == r.LocalName()) || (name == "" && r.HasServiceUUID(service)) {
				select {
				case found <- r.Address:
				default:
				}
			}
		})
	}()
	var addr bt.Address
	var err error
	select {
	case addr = <-found:
	case <-ctx.Done():
		err = ctx.Err()
	case <-time.After(sec(limit)):
		err = errors.New("BLE eszköz nem található")
	case e := <-done:
		return addr, fmt.Errorf("BLE keresés leállt: %v", e)
	}
	if stopErr := a.StopScan(); stopErr != nil {
		select {
		case <-done:
		case <-time.After(sec(1)):
		}
		return addr, stopErr
	}
	select {
	case <-done:
	case <-time.After(sec(3)):
		return addr, errors.New("BLE keresés leállítási időtúllépés")
	}
	return addr, err
}

type link struct {
	dev     bt.Device
	char    interface{ Write([]byte) (int, error) }
	events  chan []byte
	limit   time.Duration
	pending chan error
}

func connect(ctx context.Context, name string, svc, ch bt.UUID, scanSec, connectSec, timeout int) (*link, error) {
	address, err := scan(ctx, name, svc, scanSec)
	if err != nil {
		return nil, err
	}
	log.Println("BLE •", address)
	dev, err := bt.DefaultAdapter.Connect(address, bt.ConnectionParams{ConnectionTimeout: bt.NewDuration(sec(min(connectSec, 40)))})
	if err != nil {
		return nil, err
	}
	success := false
	defer func() {
		if !success {
			dev.Disconnect()
		}
	}()
	services, err := dev.DiscoverServices([]bt.UUID{svc})
	if err != nil {
		return nil, err
	}
	if len(services) == 0 {
		return nil, errors.New("hiányzó GATT szolgáltatás")
	}
	chars, err := services[0].DiscoverCharacteristics([]bt.UUID{ch})
	if err != nil {
		return nil, err
	}
	if len(chars) == 0 {
		return nil, errors.New("hiányzó GATT karakterisztika")
	}
	l := &link{dev, chars[0], make(chan []byte, 32), sec(timeout), nil}
	err = chars[0].EnableNotifications(func(b []byte) {
		select {
		case l.events <- append([]byte(nil), b...):
		default:
		}
	})
	if err != nil {
		return nil, err
	}
	success = true
	return l, nil
}
func (l *link) write(s string) error {
	// Never race a still outstanding GATT write with a later command.
	if l.pending != nil {
		select {
		case <-l.pending:
		case <-time.After(l.limit):
			return errors.New("az előző BLE írás még folyamatban van")
		}
	}
	done := make(chan error, 1)
	l.pending = done
	go func() {
		n, err := l.char.Write([]byte(s))
		if err == nil && n != len(s) {
			err = errors.New("hiányos BLE írás")
		}
		done <- err
	}()
	select {
	case err := <-done:
		l.pending = nil
		return err
	case <-time.After(l.limit):
		return errors.New("BLE írási időtúllépés")
	}
}
func (l *link) off() error {
	a := l.write("ROLLER:0")
	b := l.write("LEVEL:0")
	if a != nil && b != nil {
		return errors.New("mindkét leállítási parancs sikertelen")
	}
	timer := time.After(l.limit)
	for {
		select {
		case v := <-l.events:
			if string(v) == "ROLLER_OFF" {
				log.Println("ESP32 • ROLLER_OFF visszaigazolva")
				return nil
			}
		case <-timer:
			return errors.New("nincs ROLLER_OFF visszaigazolás, ellenőrizd a ventilátort")
		}
	}
}

type fanState struct {
	want      atomic.Int32
	connected atomic.Bool
	changed   chan struct{}
}

func (f *fanState) drive(ctx context.Context, c *Config) (result error) {
	a := c.Fan
	svc, _ := bt.ParseUUID(a.Service)
	ch, _ := bt.ParseUUID(a.Characteristic)
	l, err := connect(ctx, a.Name, svc, ch, a.Scan, a.Connect, a.Command)
	if err != nil {
		return err
	}
	defer l.dev.Disconnect()
	return f.operate(ctx, c, l)
}
func (f *fanState) operate(ctx context.Context, c *Config, l *link) (result error) {
	var err error
	a := c.Fan
	if a.Pin != nil && *a.Pin != "" {
		if err = l.write("AUTH:" + string(*a.Pin)); err != nil {
			return err
		}
		select {
		case v := <-l.events:
			switch string(v) {
			case "AUTH_OK":
			case "AUTH_FAIL", "AUTH_REQUIRED":
				return rejected
			case "AUTH_LOCKED":
				return locked
			default:
				return errors.New("ismeretlen AUTH válasz")
			}
		case <-time.After(l.limit):
			return errors.New("nincs AUTH_OK válasz")
		case <-ctx.Done():
			return nil
		}
	}
	if ctx.Err() != nil {
		return nil
	}
	defer func() {
		f.connected.Store(false)
		if e := l.off(); e != nil {
			log.Println(e)
			if result == nil {
				result = e
			}
		}
	}()
	if err = l.write("ROLLER:1"); err != nil {
		return err
	}
	last := int32(-1)
	tick := time.NewTicker(2 * time.Second)
	defer tick.Stop()
	for ctx.Err() == nil {
		n := f.want.Load()
		if n != last {
			if err = l.write(fmt.Sprintf("LEVEL:%d", n)); err != nil {
				return err
			}
			f.connected.Store(true)
			last = n
			log.Printf("BLE • LEVEL:%d elküldve", n)
		}
		select {
		case <-ctx.Done():
			return nil
		case <-f.changed:
		case v := <-l.events:
			if string(v) == "AUTH_REQUIRED" || string(v) == "AUTH_FAIL" {
				return rejected
			}
		case <-tick.C:
			if ok, e := l.dev.Connected(); e != nil || !ok {
				return errors.New("ventilátor kapcsolat megszakadt")
			}
		}
	}
	return nil
}
func (f *fanState) run(ctx context.Context, c *Config) error {
	for ctx.Err() == nil {
		err := f.drive(ctx, c)
		if errors.Is(err, rejected) {
			return err
		}
		if ctx.Err() != nil {
			if errors.Is(err, context.Canceled) {
				return nil
			}
			return err
		}
		delay := c.Fan.Retry
		if errors.Is(err, locked) {
			delay = 60
		}
		log.Println("Ventilátor •", err)
		select {
		case <-ctx.Done():
			log.Println("Nincs aktív BLE kapcsolat. Ellenőrizd a ventilátor állapotát.")
			return nil
		case <-time.After(sec(delay)):
		}
	}
	return nil
}
func measurement(i int, b []byte) float64 {
	if i == 0 && len(b) >= 4 {
		return float64(int16(binary.LittleEndian.Uint16(b[2:])))
	}
	if i == 1 && len(b) >= 2 {
		if b[0]&1 == 0 {
			return float64(b[1])
		}
		if len(b) >= 3 {
			return float64(binary.LittleEndian.Uint16(b[1:]))
		}
	}
	return missing
}
func bleSensor(ctx context.Context, s Sensor, i int, tx chan<- Reading) {
	svc := bt.New16BitUUID([]uint16{0x1818, 0x180d}[i])
	ch := bt.New16BitUUID([]uint16{0x2a63, 0x2a37}[i])
	for ctx.Err() == nil {
		l, err := connect(ctx, s.Name, svc, ch, s.Scan, 15, 3)
		if err != nil {
			log.Println("BLE szenzor •", err)
		} else {
		loop:
			for {
				select {
				case b := <-l.events:
					if n := measurement(i, b); n >= 0 {
						select {
						case tx <- single(i, n):
						case <-ctx.Done():
							break loop
						}
					}
				case <-ctx.Done():
					break loop
				case <-time.After(sec(max(s.Timeout, 10))):
					break loop
				}
			}
			l.dev.Disconnect()
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(sec(s.Retry)):
		}
	}
}
