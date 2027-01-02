package main

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"strings"
	"testing"
	"time"
)

func configFor(t *testing.T, mode string) *Config {
	t.Helper()
	c, e := parseSettings([]byte(fmt.Sprintf(`{"datasource":{"zwiftUDP_minimum_samples":1,"zwiftUDP_buffer_rate_hz":1,"zwiftUDP_buffer_seconds":1},"heart_rate_zones":{"zone_mode":"%s"}}`, mode)))
	if e != nil {
		t.Fatal(e)
	}
	return &c
}
func TestBoundaries(t *testing.T) {
	for _, mode := range []string{"power_only", "hr_only"} {
		c := controller{cfg: configFor(t, mode)}
		for i, r := range []Reading{{0, 59}, {1, 60}, {120, 129}, {121, 130}, {178, 148}, {179, 149}} {
			if c.step(0, r).Level != []int{0, 1, 1, 2, 2, 3}[i] {
				t.Fatal(mode, r)
			}
		}
	}
}
func TestAdaptiveDelay(t *testing.T) {
	c := controller{cfg: configFor(t, "higher_wins")}
	c.set(3)
	c.propose(0, 2, false)
	c.propose(20, 1, false)
	if c.deadline != 70 {
		t.Fatal(c)
	}
	c.propose(30, 2, false)
	if c.deadline != 110 {
		t.Fatal(c)
	}
	c.propose(110, 1, false)
	if c.level != 1 {
		t.Fatal(c)
	}
	c.propose(111, 0, true)
	if c.level != 0 {
		t.Fatal(c)
	}
}
func TestIgnoredZero(t *testing.T) {
	c := controller{cfg: configFor(t, "hr_only")}
	c.cfg.Power.Immediate = true
	c.step(0, Reading{300, 165})
	if c.step(1, Reading{0, 55}).Countdown != 60 {
		t.Fatal(c)
	}
}
func TestHoldAndReturn(t *testing.T) {
	c := controller{cfg: configFor(t, "higher_wins")}
	if c.step(0, Reading{50, 160}).Level != 3 || !c.step(15, Reading{4000, 255}).Holding {
		t.Fatal(c)
	}
	if c.step(20, single(0, 120)).Countdown != 60 || !c.step(1819, empty).Holding || c.step(1820, empty).Level != 0 {
		t.Fatal(c)
	}
}
func TestManual(t *testing.T) {
	c := controller{cfg: configFor(t, "higher_wins")}
	c.command(1)
	if c.step(2000, Reading{300, 59}).Level != 1 {
		t.Fatal(c)
	}
	c.command(missing)
	if c.step(2001, empty).Level != 3 {
		t.Fatal(c)
	}
}
func TestAverage(t *testing.T) {
	var a average
	w := Sensor{Seconds: 3, Capacity: 3, Minimum: 2, Timeout: 10}
	if a.update(w, 0, 100) != missing || a.update(w, 1, 101) != 100 || a.update(w, 6, 201) != 151 || a.update(w, 16, 300) != missing {
		t.Fatal(a)
	}
}
func TestBLE(t *testing.T) {
	if measurement(0, []byte{0, 0, 254, 255}) != -2 || measurement(1, []byte{0, 167}) != 167 || measurement(1, []byte{1, 2, 1}) != 258 || measurement(1, []byte{1, 2}) != missing {
		t.Fatal("BLE")
	}
}
func TestUDP(t *testing.T) {
	if packet([]byte(`{"power":true,"heartrate":145}`)) != single(1, 145) || packet([]byte("[]")) != empty || packet([]byte("{")) != empty {
		t.Fatal("UDP")
	}
}
func TestPlayer(t *testing.T) {
	b := []byte{8, 42, 88, 150, 1, 96, 200, 1}
	if v, e := player(b, 42); e != nil || v != (Reading{200, 150}) {
		t.Fatal(v, e)
	}
	for _, bad := range [][]byte{b[:7], {8, 42, 98, 0}, {8, 41}} {
		if _, e := player(bad, 42); e == nil {
			t.Fatal("corrupt PlayerState")
		}
	}
}
func TestANTFrames(t *testing.T) {
	b := append([]byte{0, 0xa4, 0, 1, 1}, frame(0x4e, 1, 2)...)
	end := b[len(b)-1]
	b = b[:len(b)-1]
	if nextFrame(&b) != nil {
		t.Fatal(b)
	}
	b = append(b, end)
	if string(nextFrame(&b)) != "\x4e\x01\x02" {
		t.Fatal(b)
	}
}
func TestANTCoasting(t *testing.T) {
	var m meter
	p := []byte{16, 1, 0, 0, 0, 0, 44, 1}
	if m.watts(p, 0) != 300 || m.watts(p, 2) != missing || m.watts(p, 3) != 0 {
		t.Fatal(m)
	}
	m.watts([]byte{18, 255, 0, 0, 255, 255, 255, 255}, 5)
	if m.watts([]byte{18, 0, 0, 0, 127, 0, 63, 0}, 6) != 201 {
		t.Fatal(m)
	}
}
func TestInvalidConfig(t *testing.T) {
	for _, b := range []string{"null", `{"power_zones":{"ftp":-1}}`, `{"datasource":{"power_source":"bad"}}`, `{"ble_fan":{"command_timeout":0}}`} {
		if _, e := parseSettings([]byte(b)); e == nil {
			t.Fatal(b)
		}
	}
}

type fakeHTTP func(*http.Request) (*http.Response, error)

func (f fakeHTTP) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
func TestPoll(t *testing.T) {
	responses := map[string]string{
		tokenURL:                  `{"access_token":"fake","expires_in":120}`,
		base + "/api/profiles/me": `{"id":42}`,
		base + "/api/profiles/42/activities?limit=1": `[{"worldId":2}]`,
		base + "/relay/worlds/2/players/42":          string([]byte{8, 42, 88, 150, 1, 96, 200, 1}),
	}
	s := session{client: &http.Client{Timeout: time.Second, Transport: fakeHTTP(func(r *http.Request) (*http.Response, error) {
		data, ok := responses[r.URL.String()]
		if !ok {
			t.Fatal(r.URL)
		}
		if r.Method == "GET" && r.Header.Get("Authorization") != "Bearer fake" {
			t.Fatal("token")
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(data))}, nil
	})}}
	if v, e := s.poll(context.Background()); e != nil || v != (Reading{200, 150}) {
		t.Fatal(v, e)
	}
}

type fakeWriter func([]byte) (int, error)

func (w fakeWriter) Write(b []byte) (int, error) { return w(b) }
func TestCommands(t *testing.T) {
	for _, reply := range []string{"AUTH_OK", "AUTH_FAIL"} {
		cfg := configFor(t, "higher_wins")
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		l := &link{events: make(chan []byte, 8), limit: time.Second}
		var commands []string
		l.char = fakeWriter(func(b []byte) (int, error) {
			commands = append(commands, string(b))
			switch string(b) {
			case "AUTH:123456":
				l.events <- []byte(reply)
			case "LEVEL:2":
				cancel()
			case "ROLLER:0":
				l.events <- []byte("ROLLER_OFF")
			}
			return len(b), nil
		})
		f := fanState{}
		f.want.Store(2)
		err := f.operate(ctx, cfg, l)
		cancel()
		if reply == "AUTH_FAIL" {
			if err != rejected || len(commands) != 1 {
				t.Fatal(commands, err)
			}
		} else if err != nil || strings.Join(commands, ",") != "AUTH:123456,ROLLER:1,LEVEL:2,ROLLER:0,LEVEL:0" {
			t.Fatal(commands, err)
		}
	}
}
func TestPIN(t *testing.T) {
	c, e := parseSettings([]byte(`{"ble_fan":{"pin_code":123456}}`))
	if e != nil || c.Fan.Pin == nil || *c.Fan.Pin != "123456" {
		t.Fatal(e)
	}
	if _, e = parseSettings([]byte(`{"ble_fan":{"pin_code":"12x"}}`)); e == nil {
		t.Fatal("invalid PIN")
	}
}
