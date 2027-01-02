package main

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"log"
	"math"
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
		Retries        int    `json:"max_retries"`
		Retry          int    `json:"reconnect_interval"`
		Service        string `json:"service_uuid"`
		Characteristic string `json:"characteristic_uuid"`
		Pin            *PIN   `json:"pin_code"`
	} `json:"ble_fan"`
	Data map[string]any `json:"datasource"`
	API  struct {
		Username, Password string
		Separate           bool    `json:"separate_window"`
		Interval           float64 `json:"poll_interval"`
	} `json:"zwift_api"`
	HUD struct {
		Sound    bool    `json:"sound_enabled"`
		Volume   float64 `json:"sound_volume"`
		Opacity  int
		Exit     bool                                `json:"close_at_zwiftapp_exe"`
		Save     bool                                `json:"save_hud_settings"`
		Geometry map[string]struct{ X, Y, W, H int } `json:"window_geometry"`
	} `json:"hud"`
	Sensors [2]Sensor `json:"-"`
}
type Sensor struct {
	Source, Name                                                  string
	ID, Seconds, Capacity, Minimum, Timeout, Scan, Retry, Retries int
}

func (c *Config) uses(src string) bool {
	return c.Sensors[0].Source == src || c.Sensors[1].Source == src
}
func sec(n int) time.Duration                  { return time.Duration(n) * time.Second }
func (c *Config) text(k string) string         { s, _ := c.Data[k].(string); return s }
func parseSettings(raw []byte) (Config, error) { return parseConfig(raw, true) }
func parseConfig(raw []byte, strict bool) (Config, error) {
	var c Config
	bad := func(key string) (Config, error) { return c, fmt.Errorf("hibás beállítás: %s", key) }
	data, e := merged(raw, strict)
	if e != nil {
		return c, e
	}
	if json.Unmarshal(data, &c) != nil {
		return bad("JSON")
	}
	p, h := &c.Power, &c.HR
	if p.Min >= p.Max || p.Z1 >= p.Z2 || h.Z1 >= h.Z2 || h.Rest >= h.MaxHR {
		if strict {
			return bad("zónahatárok")
		}
		log.Println("Érvénytelen zónahatárok javítása")
		if p.Min >= p.Max {
			p.Min, p.Max = 0, 1000
		}
		if p.Z1 >= p.Z2 {
			p.Z1, p.Z2 = 60, 89
		}
		if h.Z1 >= h.Z2 {
			h.Z1, h.Z2 = 70, 80
		}
		if h.Rest >= h.MaxHR {
			h.Rest = h.MaxHR - 1
		}
	}
	if !h.Enabled {
		h.Mode = "power_only"
		c.Data["hr_source"] = nil
	}
	for _, field := range []*string{&c.Fan.Service, &c.Fan.Characteristic} {
		if uuid, ok := canonicalUUID(*field); ok {
			*field = uuid
		} else if strict {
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
		s.Retries = number(kind + "_" + id + "_max_retries")
		if s.Source == "zwiftudp" && float64(s.Timeout) <= c.API.Interval {
			s.Timeout = int(math.Ceil(2*c.API.Interval + 5))
		}
		s.Capacity = s.Seconds * rate
		s.Minimum = min(s.Capacity, s.Minimum)
	}
	return c, nil
}

// Expand Bluetooth SIG short forms, and validate separators before asking
// the platform library to parse untrusted configuration text.
func canonicalUUID(s string) (string, bool) {
	if len(s) == 36 {
		for _, i := range []int{8, 13, 18, 23} {
			if s[i] != '-' {
				return "", false
			}
		}
		s = strings.ReplaceAll(s, "-", "")
		if len(s) != 32 {
			return "", false
		}
	}
	if strings.Trim(s, "0123456789abcdefABCDEF") != "" {
		return "", false
	}
	switch len(s) {
	case 4, 8:
	case 32:
		s = s[:8] + "-" + s[8:12] + "-" + s[12:16] + "-" + s[16:20] + "-" + s[20:]
	default:
		return "", false
	}
	uuid, err := bluetooth.ParseUUID(s)
	return uuid.String(), err == nil
}
