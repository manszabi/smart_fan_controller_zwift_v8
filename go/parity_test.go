package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestDecisionsNeedNewData(t *testing.T) {
	cfg := configFor(t, "power_only")
	cfg.Global.Cooldown = 4
	c := controller{cfg: cfg}
	for _, r := range []Reading{empty, {3000, 70}, {missing, 180}} {
		if d := c.step(0, r); d.Decided {
			t.Fatal(d)
		}
	}
	if d := c.step(1, single(0, 0)); !d.Decided || d.Level != 0 {
		t.Fatal(d)
	}
	c.step(2, single(0, 300))
	if d := c.step(3, single(0, 150)); d.Countdown != 4 {
		t.Fatal(d)
	}
	for _, r := range []Reading{empty, single(0, 3000)} {
		if d := c.step(7, r); d.Level != 3 {
			t.Fatal(d)
		}
	}
	if d := c.step(8, single(0, 150)); d.Level != 2 {
		t.Fatal(d)
	}
}

func TestPartialLoss(t *testing.T) {
	cfg := configFor(t, "higher_wins")
	cfg.Sensors[0] = Sensor{Source: "ble", Timeout: 5, Minimum: 1, Capacity: 1, Seconds: 1}
	cfg.Global.Cooldown = 0
	c := controller{cfg: cfg}
	c.step(0, Reading{300, 90})
	if d := c.step(5, empty); d.Power != missing || d.HR != 90 || d.Level != 3 || d.Holding {
		t.Fatal(d)
	}
	if d := c.step(6, single(1, 90)); d.Level != 1 {
		t.Fatal(d)
	}
}

func TestV8Settings(t *testing.T) {
	raw := []byte(`{"ble":{"pin_code":"0099"},"power_zones":{"ftp":0.0},"heart_rate_zones":{"enabled":false},"hud":{"close_at_zwiftapp.exe":false},"zwift_api":{"poll_interval":15.2},"datasource":{"ant_hr_max_retries":15,"ant_power_reconnect_interval":12}}`)
	c, e := parseSettings(raw)
	if e != nil || c.Power.FTP != 0 || c.Fan.Pin == nil || *c.Fan.Pin != "0099" || c.HUD.Exit || c.Sensors[0].Timeout != 36 || c.Sensors[1].Source != "" || c.HR.Mode != "power_only" {
		t.Fatal(e, c)
	}
	if delay, retries := c.antRetry(); delay != 12 || retries != 15 {
		t.Fatal(delay, retries)
	}
	raw = []byte(`{"power_zones":{"ftp":201,"z1_max_percent":89,"z2_max_percent":88},"global_settings":{"cooldown_seconds":601}}`)
	if _, e = parseSettings(raw); e == nil {
		t.Fatal("strict check accepted invalid settings")
	}
	c, e = parseConfig(raw, false)
	if e != nil || c.Power.FTP != 201 || c.Power.Z1 != 60 || c.Power.Z2 != 89 || c.Global.Cooldown != 120 {
		t.Fatal(e, c)
	}
}

func TestMalformedFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "settings.json")
	if _, e := loadSettings(path, true); e == nil {
		t.Fatal("missing file")
	}
	if _, e := loadSettings(path, false); e != nil {
		t.Fatal(e)
	}
	if e := os.WriteFile(path, []byte("{"), 0600); e != nil {
		t.Fatal(e)
	}
	if _, e := loadSettings(path, true); e == nil {
		t.Fatal("malformed file")
	}
	if _, e := os.Stat(path + ".incorrect"); !os.IsNotExist(e) {
		t.Fatal(e)
	}
	if _, e := loadSettings(path, false); e != nil {
		t.Fatal(e)
	}
	if e := os.WriteFile(path, []byte("["), 0600); e != nil {
		t.Fatal(e)
	}
	if _, e := loadSettings(path, false); e != nil {
		t.Fatal(e)
	}
	if e := mergeSettings(path, func(map[string]any) error { return nil }); e == nil {
		t.Fatal("overwriting damaged JSON")
	}
	for _, p := range []string{path, path + ".incorrect"} {
		if b, e := os.ReadFile(p); e != nil || string(b) != "[" {
			t.Fatal(p, e)
		}
	}
}

func TestWaitingFan(t *testing.T) {
	cfg := configFor(t, "higher_wins")
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	l := &link{events: make(chan []byte, 8), limit: time.Second}
	var commands []string
	l.char = fakeWriter(func(b []byte) (int, error) {
		commands = append(commands, string(b))
		switch string(b) {
		case "AUTH:123456":
			l.events <- []byte("AUTH_OK")
		case "ROLLER:0":
			l.events <- []byte("ROLLER_OFF")
		}
		return len(b), nil
	})
	f := fanState{}
	f.want.Store(missing)
	ready := make(chan struct{})
	go func() {
		defer close(ready)
		for ctx.Err() == nil && !f.connected.Load() {
			time.Sleep(time.Millisecond)
		}
		cancel()
	}()
	err := f.operate(ctx, cfg, l)
	<-ready
	if err != nil || strings.Join(commands, ",") != "AUTH:123456,ROLLER:1,ROLLER:0,LEVEL:0" {
		t.Fatal(commands, err)
	}
}

func TestZwiftPacketAndRetry(t *testing.T) {
	var b backoff
	for _, d := range []int{5, 10, 20, 40, 60, 60} {
		if b.delay(true, 0) != d {
			t.Fatal(d)
		}
	}
	if b.delay(true, 999) != 120 {
		t.Fatal("retry-after")
	}
	for _, d := range []int{2, 4, 8, 16, 30, 30} {
		if b.delay(false, 0) != d {
			t.Fatal(d)
		}
	}
	s := session{rider: 42, cadence: 1500000, speed: 30210000}
	p := s.packet(Reading{201, 140}, 7, 123.5)
	if len(p) != 8 || p["power"] != 201. || p["heartrate"] != 140. || p["speed_kmh"] != 30.2 || p["cadence"] != 90. || p["timestamp"] != p["last_update"] || p["rider_id"] != uint64(42) || p["total_packets"] != 7 {
		t.Fatal(p)
	}
}

func TestSettingsMerge(t *testing.T) {
	path := filepath.Join(t.TempDir(), "settings.json")
	if e := os.WriteFile(path, []byte(`{"extra":9007199254740993,"zwift_api":{"password":"dummy"},"hud":{}}`), 0600); e != nil {
		t.Fatal(e)
	}
	if e := mergeSettings(path, func(doc map[string]any) error { doc["hud"].(map[string]any)["opacity"] = 46; return nil }); e != nil {
		t.Fatal(e)
	}
	b, e := os.ReadFile(path)
	if e != nil || !strings.Contains(string(b), "9007199254740993") || !strings.Contains(string(b), "dummy") || !strings.Contains(string(b), `"opacity": 46`) {
		t.Fatal(e, string(b))
	}
}

func TestBluetoothUUIDs(t *testing.T) {
	for _, raw := range []string{"ffe0", "0000FFE0", "0000ffe000001000800000805f9b34fb", "0000ffe0-0000-1000-8000-00805f9b34fb"} {
		if uuid, ok := canonicalUUID(raw); !ok || uuid != "0000ffe0-0000-1000-8000-00805f9b34fb" {
			t.Fatal(raw, uuid, ok)
		}
	}
	if _, e := parseSettings([]byte(`{"ble_fan":{"service_uuid":"wrong"}}`)); e == nil {
		t.Fatal("invalid UUID")
	}
}
