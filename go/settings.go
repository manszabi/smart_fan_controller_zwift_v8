package main

import (
	"encoding/json"
	"fmt"
	"log"
	"math"
	"os"
	"path/filepath"
	"strings"
	"time"
	"unicode/utf8"
)

func bounds(k string) (int, int) {
	switch k {
	case "ftp", "min_watt":
		return 0, 1000
	case "max_watt":
		return 0, 3000
	case "z1_max_percent", "z2_max_percent":
		return 1, 100
	case "max_hr":
		return 100, 220
	case "resting_hr", "valid_min_hr":
		return 30, 100
	case "valid_max_hr":
		return 150, 300
	case "cooldown_seconds":
		return 0, 600
	case "command_timeout":
		return 1, 30
	case "opacity":
		return 20, 100
	case "zwift_udp_port":
		return 1024, 65535
	}
	switch {
	case strings.HasSuffix(k, "device_id"):
		return 0, 65535
	case strings.HasSuffix(k, "minimum_samples"):
		return 1, 600
	case strings.HasSuffix(k, "max_retries"):
		return 1, 100
	case strings.HasSuffix(k, "dropout_timeout"):
		return 1, 300
	}
	return 1, 60
}
func normalize(k string, v, def any) (any, bool) {
	s, str := v.(string)
	n, num := v.(float64)
	switch k {
	case "power_source", "hr_source":
		return v, v == nil || s == "antplus" || s == "ble" || s == "zwiftudp"
	case "zone_mode":
		return s, s == "power_only" || s == "hr_only" || s == "higher_wins"
	case "pin_code":
		if v == nil {
			return nil, true
		}
		if num && n >= 0 && n <= 999999 && math.Trunc(n) == n {
			return fmt.Sprint(int(n)), true
		}
		return s, str && len(s) >= 1 && len(s) <= 20 && strings.Trim(s, "0123456789") == ""
	case "username", "password":
		return s, str
	case "window_geometry":
		screens, ok := v.(map[string]any)
		out := map[string]map[string]int{}
		for name, rect := range screens {
			r, _ := rect.(map[string]any)
			box := map[string]int{}
			for _, key := range []string{"x", "y", "w", "h"} {
				if x, ok := r[key].(float64); ok {
					box[key] = int(x)
				}
			}
			if len(box) == 4 {
				out[name] = box
			}
		}
		return out, ok
	case "poll_interval":
		return n, num && n >= 3 && n <= 60
	case "sound_volume":
		return n, num && n >= 0 && n <= 1
	}
	s = strings.TrimSpace(s)
	switch def.(type) {
	case bool:
		_, ok := v.(bool)
		return v, ok
	case string:
		return s, str && s != ""
	case nil:
		if v == nil {
			return nil, true
		}
		if !str {
			return nil, false
		}
		if s == "" || strings.EqualFold(s, "null") || k != "log_directory" && strings.EqualFold(s, "none") {
			return nil, true
		}
		return s, true
	}
	lo, hi := bounds(k)
	return int(n), num && n == math.Trunc(n) && n >= float64(lo) && n <= float64(hi)
}
func object(raw []byte) (map[string]any, error) {
	var sections map[string]any
	if !utf8.Valid(raw) || json.Unmarshal([]byte(strings.TrimPrefix(string(raw), "\ufeff")), &sections) != nil || sections == nil {
		return nil, fmt.Errorf("hibás JSON")
	}
	return sections, nil
}
func merged(raw []byte, strict bool) ([]byte, error) {
	sections, err := object(raw)
	if err != nil {
		return nil, err
	}
	dst, err := object(defaults)
	if err != nil {
		return nil, err
	}
	for name, fields := range sections {
		if name == "ble" {
			if _, ok := sections["ble_fan"].(map[string]any); ok {
				continue
			}
			name = "ble_fan"
		}
		target, ok := dst[name].(map[string]any)
		if !ok {
			log.Println("Ismeretlen szakasz:", name)
			continue
		}
		obj, ok := fields.(map[string]any)
		if !ok {
			if strict {
				return nil, fmt.Errorf("hibás szakasz: %s", name)
			}
			log.Println("Hibás szakasz:", name)
			continue
		}
		for key, val := range obj {
			if name == "hud" && key == "close_at_zwiftapp.exe" {
				if _, ok := obj["close_at_zwiftapp_exe"]; ok {
					continue
				}
				key = "close_at_zwiftapp_exe"
			}
			def, ok := target[key]
			if !ok {
				if !strings.HasPrefix(key, "_") && !strings.HasPrefix(key, "//") {
					log.Printf("Ismeretlen beállítás: %s.%s", name, key)
				}
				continue
			}
			if v, ok := normalize(key, val, def); ok {
				target[key] = v
			} else if strict {
				return nil, fmt.Errorf("hibás beállítás: %s.%s", name, key)
			} else {
				log.Printf("Érvénytelen beállítás: %s.%s. Alapérték használata.", name, key)
			}
		}
	}
	return json.Marshal(dst)
}
func privateCopy(path string, data []byte) error {
	f, e := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if e != nil {
		return e
	}
	_, e = f.Write(data)
	if e == nil {
		e = f.Sync()
	}
	closeErr := f.Close()
	if e != nil {
		return e
	}
	return closeErr
}
func loadSettings(path string, strict bool) (Config, error) {
	b, e := os.ReadFile(path)
	if !strict && os.IsNotExist(e) {
		if e = os.MkdirAll(filepath.Dir(path), 0700); e == nil {
			e = privateCopy(path, defaults)
		}
		b = defaults
	}
	if e != nil {
		return Config{}, e
	}
	if _, err := object(b); !strict && err != nil {
		if e = replacePrivate(path+".incorrect", b); e != nil {
			log.Println("A hibás JSON biztonsági másolata nem menthető.")
		}
		log.Println("Hibás JSON, alapbeállítások használata.")
		b = defaults
	}
	return parseConfig(b, strict)
}

// Called under the companion file lock. Always reload the latest document.
func mergeSettings(path string, edit func(map[string]any) error) error {
	raw, e := os.ReadFile(path)
	if e != nil {
		return e
	}
	// UseNumber preserves large identifiers in unrelated sections.
	dec := json.NewDecoder(strings.NewReader(strings.TrimPrefix(string(raw), "\ufeff")))
	dec.UseNumber()
	var doc map[string]any
	if _, e = object(raw); e != nil {
		return e
	}
	if e = dec.Decode(&doc); e != nil {
		return e
	}
	if e = edit(doc); e != nil {
		return e
	}
	b, e := json.MarshalIndent(doc, "", "  ")
	if e != nil {
		return e
	}
	return replacePrivate(path, append(b, '\n'))
}

func replacePrivate(path string, b []byte) error {
	tmp, e := os.CreateTemp(filepath.Dir(path), filepath.Base(path)+".*.tmp")
	if e != nil {
		return e
	}
	defer os.Remove(tmp.Name())
	if _, e = tmp.Write(b); e == nil {
		e = tmp.Sync()
	}
	closeErr := tmp.Close()
	if e != nil {
		return e
	}
	if closeErr != nil {
		return closeErr
	}
	for i := 0; i < 10; i++ {
		if e = os.Rename(tmp.Name(), path); e == nil {
			return nil
		}
		time.Sleep(25 * time.Millisecond)
	}
	return e
}
