package main

import (
	"context"
	"encoding/binary"
	"fmt"
	"log"
	"math"
	"time"
)

func xor(b []byte) byte {
	var result byte
	for _, v := range b {
		result ^= v
	}
	return result
}
func frame(id byte, p ...byte) []byte {
	data := append([]byte{0xa4, byte(len(p)), id}, p...)
	return append(data, xor(data))
}
func nextFrame(b *[]byte) []byte {
	for len(*b) > 0 {
		v := *b
		if v[0] == 0xa4 {
			if len(v) < 2 {
				return nil
			}
			n := int(v[1]) + 4
			if len(v) < n {
				return nil
			}
			if xor(v[:n]) == 0 {
				*b = v[n:]
				return v[2 : n-1]
			}
		}
		*b = v[1:]
	}
	return nil
}

type meter struct {
	standard, crank, active bool
	event, counter          byte
	period, torque          uint16
	last                    float64
}

func (m *meter) watts(b []byte, t float64) float64 {
	if len(b) < 8 {
		return missing
	}
	value := binary.LittleEndian.Uint16(b[6:])
	switch b[0] {
	case 16:
		if !m.standard || m.event != b[1] {
			m.standard = true
			m.event = b[1]
			m.active = true
			m.last = t
			return float64(value)
		}
	case 18:
		if !m.crank || m.counter != b[1] {
			period := binary.LittleEndian.Uint16(b[4:])
			dt, dq, prev := period-m.period, value-m.torque, m.crank
			m.counter, m.period, m.torque, m.crank = b[1], period, value, true
			if !prev {
				return missing
			}
			if dt > 0 {
				m.last = t
				m.active = true
				return math.Trunc(128 * math.Pi * float64(dq) / float64(dt))
			}
		}
	default:
		return missing
	}
	if m.active && t-m.last >= 3 {
		m.last = t - 2
		return 0
	}
	return missing
}

type usbStick interface {
	read([]byte) (int, error)
	write([]byte) error
	close()
}

func antSession(ctx context.Context, c *Config, tx chan<- Reading, received *bool) error {
	dev, err := openStick()
	if err != nil {
		return err
	}
	defer dev.close()
	if err = dev.write(frame(0x4a, 0)); err != nil {
		return err
	}
	time.Sleep(650 * time.Millisecond)
	if err = dev.write(frame(0x46, 0, 0xb9, 0xa5, 0x21, 0xfb, 0xbd, 0x72, 0xc3, 0x45)); err != nil {
		return err
	}
	for i, s := range c.Sensors {
		if s.Source != "antplus" {
			continue
		}
		ch, profile, period := byte(i), []byte{11, 120}[i], []int{8182, 8070}[i]
		for _, cmd := range [][]byte{
			frame(0x42, ch, 0, 0), frame(0x51, ch, byte(s.ID), byte(s.ID>>8), profile, 0),
			frame(0x43, ch, byte(period), byte(period>>8)), frame(0x45, ch, 57), frame(0x44, ch, 255), frame(0x4b, ch),
		} {
			time.Sleep(50 * time.Millisecond)
			if err = dev.write(cmd); err != nil {
				return err
			}
		}
	}
	log.Println("ANT+ • keresés")
	var m meter
	var seen [2]bool
	start := time.Now()
	deadline := start.Add(sec(60))
	buf := make([]byte, 512)
	var data []byte
	for ctx.Err() == nil {
		if time.Now().After(deadline) {
			return fmt.Errorf("ANT+ időtúllépés")
		}
		n, e := dev.read(buf)
		if e != nil {
			return e
		}
		data = append(data, buf[:n]...)
		for b := nextFrame(&data); b != nil; b = nextFrame(&data) {
			if len(b) < 2 {
				continue
			}
			i := int(b[1])
			if b[0] == 0x40 && len(b) >= 4 && ((b[2] != 1 && b[3] != 0) || (b[2] == 1 && (b[3] == 1 || b[3] == 7))) {
				return fmt.Errorf("ANT+ válasz %x", b)
			}
			if b[0] == 0x51 && len(b) >= 4 {
				log.Printf("ANT+ • %d. csatorna, azonosító %d", i, binary.LittleEndian.Uint16(b[2:]))
			}
			if len(b) < 10 || (b[0] != 0x4e && b[0] != 0x4f) || i > 1 || c.Sensors[i].Source != "antplus" {
				continue
			}
			*received = true
			deadline = time.Now().Add(sec(30))
			if !seen[i] {
				seen[i] = true
				if err = dev.write(frame(0x4d, b[1], 0x51)); err != nil {
					return err
				}
			}
			v := float64(b[9])
			if i == 0 {
				v = m.watts(b[2:], time.Since(start).Seconds())
			}
			if v >= 0 {
				select {
				case tx <- single(i, v):
				case <-ctx.Done():
					return nil
				}
			}
		}
	}
	return nil
}
func (c *Config) antRetry() (int, int) {
	maximum := func(k string) int { return int(max(c.Data["ant_power_"+k].(float64), c.Data["ant_hr_"+k].(float64))) }
	return maximum("reconnect_interval"), maximum("max_retries")
}
func ant(ctx context.Context, c *Config, tx chan<- Reading) {
	delay, limit := c.antRetry()
	wait := 500 * time.Millisecond
	failures := 0
	for ctx.Err() == nil {
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
		received := false
		if err := antSession(ctx, c, tx, &received); err != nil {
			log.Println("ANT+ •", err)
		}
		wait = sec(delay)
		failures++
		if received {
			failures = 0
		}
		if failures >= limit {
			failures = 0
			wait += sec(30)
		}
	}
}
