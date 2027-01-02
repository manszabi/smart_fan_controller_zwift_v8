package main

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"strings"
	"time"
	"tinygo.org/x/bluetooth"
)

//go:embed settings.example.json
var defaults []byte

type PIN string

func (p *PIN) UnmarshalJSON(b []byte) error {
	var value string
	if json.Unmarshal(b, &value) != nil {
		var n uint32
		if json.Unmarshal(b, &n) != nil || n > 999999 {
			return fmt.Errorf("hibás PIN")
		}
		value = fmt.Sprint(n)
	}
	if len(value) < 1 || len(value) > 20 || strings.Trim(value, "0123456789") != "" {
		return fmt.Errorf("hibás PIN")
	}
	*p = PIN(value)
	return nil
}

type Config struct {
	Global struct {
		Cooldown  int `json:"cooldown_seconds"`
		Logging   bool
		Directory string `json:"log_directory"`
	} `json:"global_settings"`
	Power struct {
		FTP       int
		Min       int  `json:"min_watt"`
		Max       int  `json:"max_watt"`
		Z1        int  `json:"z1_max_percent"`
		Z2        int  `json:"z2_max_percent"`
		Immediate bool `json:"zero_power_immediate"`
	} `json:"power_zones"`
	HR struct {
		Enabled   bool
		MaxHR     int    `json:"max_hr"`
		Rest      int    `json:"resting_hr"`
		Min       int    `json:"valid_min_hr"`
		Max       int    `json:"valid_max_hr"`
		Z1        int    `json:"z1_max_percent"`
		Z2        int    `json:"z2_max_percent"`
		Mode      string `json:"zone_mode"`
		Immediate bool   `json:"zero_hr_immediate"`
	} `json:"heart_rate_zones"`
	Fan struct {
		Name           string `json:"device_name"`
		Scan           int    `json:"scan_timeout"`
		Connect        int    `json:"connection_timeout"`
		Command        int    `json:"command_timeout"`
		Retry          int    `json:"reconnect_interval"`
		Service        string `json:"service_uuid"`
		Characteristic string `json:"characteristic_uuid"`
		Pin            *PIN   `json:"pin_code"`
	} `json:"ble_fan"`
	Data map[string]any `json:"datasource"`
	API  struct {
		Username, Password string
		Interval           float64 `json:"poll_interval"`
	} `json:"zwift_api"`
	HUD struct {
		Sound    bool    `json:"sound_enabled"`
		Volume   float64 `json:"sound_volume"`
		Opacity  int
		Exit     bool                          `json:"close_at_zwiftapp_exe"`
		Save     bool                          `json:"save_hud_settings"`
		Geometry map[string]struct{ X, Y int } `json:"window_geometry"`
	} `json:"hud"`
	Sensors [2]Sensor `json:"-"`
}
type Sensor struct {
	Source, Name                                         string
	ID, Seconds, Capacity, Minimum, Timeout, Scan, Retry int
}

func (c *Config) uses(src string) bool {
	return c.Sensors[0].Source == src || c.Sensors[1].Source == src
}
func sec(n int) time.Duration          { return time.Duration(n) * time.Second }
func (c *Config) text(k string) string { s, _ := c.Data[k].(string); return s }
func parseSettings(raw []byte) (Config, error) {
	var c Config
	bad := func(key string) (Config, error) { return c, fmt.Errorf("hibás beállítás: %s", key) }
	if err := json.Unmarshal(defaults, &c); err != nil {
		return c, err
	}
	raw = []byte(strings.TrimPrefix(string(raw), "\ufeff"))
	var sections map[string]json.RawMessage
	if json.Unmarshal(raw, &sections) != nil || sections == nil || json.Unmarshal(raw, &c) != nil {
		return bad("JSON")
	}
	for k, v := range sections {
		if string(v) == "null" {
			return bad(k)
		}
	}
	p, h := c.Power, c.HR
	valid := func(a, b int) bool { return a > 0 && a < b && b <= 100 }
	if !valid(p.Z1, p.Z2) || p.FTP <= 0 || p.FTP > 65535 || p.Min < 0 || p.Max < 2 || p.Max > 3000 || p.Min >= p.Max {
		return bad("power_zones")
	}
	if !valid(h.Z1, h.Z2) || h.MaxHR <= h.Rest || h.Rest < 0 || h.MaxHR > 65535 || h.Min < 0 || h.Min >= h.Max || h.Max > 65535 {
		return bad("heart_rate_zones")
	}
	if !h.Enabled {
		c.HR.Mode = "power_only"
		c.Data["hr_source"] = nil
	}
	switch c.HR.Mode {
	case "hr_only", "power_only", "higher_wins":
	default:
		return bad("zone_mode")
	}
	if c.Global.Cooldown < 0 || c.HUD.Volume < 0 || c.HUD.Volume > 1 || c.HUD.Opacity < 1 || c.HUD.Opacity > 100 || c.API.Interval < 0 || c.API.Interval > 3600 {
		return bad("időzítés / HUD")
	}
	for _, v := range []int{c.Fan.Scan, c.Fan.Connect, c.Fan.Retry, c.Fan.Command} {
		if v < 1 || v > 3600 {
			return bad("ble_fan")
		}
	}
	for _, uuid := range []string{c.Fan.Service, c.Fan.Characteristic} {
		if _, err := bluetooth.ParseUUID(uuid); err != nil {
			return bad("UUID")
		}
	}
	number := func(key string) int {
		v, ok := c.Data[key].(float64)
		if !ok || v != float64(int(v)) {
			return -1
		}
		return int(v)
	}
	if port := number("zwift_udp_port"); port < 1 || port > 65535 || c.text("zwift_udp_host") == "" {
		return bad("zwift_udp_host/port")
	}
	for i, id := range []string{"power", "hr"} {
		s := &c.Sensors[i]
		s.Source = c.text(id + "_source")
		prefix, kind := "BLE", "ble"
		switch s.Source {
		case "antplus":
			prefix, kind = "ANT", "ant"
		case "zwiftudp":
			prefix = "zwiftUDP"
		case "ble":
		case "":
			if c.Data[id+"_source"] != nil {
				return bad(id + "_source")
			}
		default:
			return bad(id + "_source")
		}
		s.Seconds = number(prefix + "_buffer_seconds")
		s.Timeout = number(prefix + "_dropout_timeout")
		rate := number(prefix + "_buffer_rate_hz")
		s.Minimum = number(prefix + "_minimum_samples")
		s.Name = c.text("ble_" + id + "_device_name")
		s.ID = number("ant_" + id + "_device_id")
		s.Scan = number("ble_" + id + "_scan_timeout")
		s.Retry = number(kind + "_" + id + "_reconnect_interval")
		if rate < 1 || rate > 1000 || s.Seconds < 1 || s.Seconds > 3600 || s.Timeout < 1 || s.Timeout > 86400 || s.Minimum < 1 || s.ID < 0 || s.ID > 65535 || s.Scan < 1 || s.Scan > 300 || s.Retry < 1 || s.Retry > 3600 {
			return bad("datasource / " + id)
		}
		s.Capacity = s.Seconds * rate
		s.Minimum = min(s.Capacity, s.Minimum)
	}
	return c, nil
}
