package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"google.golang.org/protobuf/encoding/protowire"
)

func packet(b []byte) Reading {
	var m map[string]any
	r := empty
	if utf8.Valid(b) && json.Unmarshal(b, &m) == nil {
		for i, key := range []string{"power", "heartrate"} {
			if v, ok := m[key].(float64); ok {
				r[i] = v
			}
		}
	}
	return r
}
func (c *Config) filter(r Reading) Reading {
	for i, s := range c.Sensors {
		if s.Source != "zwiftudp" {
			r[i] = missing
		}
	}
	return r
}
func udp(ctx context.Context, c *Config, o options, tx chan<- Reading) error {
	addr := net.JoinHostPort(c.text("zwift_udp_host"), fmt.Sprint(c.Data["zwift_udp_port"]))
	var conn net.PacketConn
	for attempt := 1; ; attempt++ {
		var err error
		conn, err = net.ListenPacket("udp", addr)
		if err == nil {
			break
		}
		delay := sec(min(attempt*5, 60))
		log.Printf("Zwift UDP • %v. Újrapróbálkozás %v múlva.", err, delay)
		if !waitFor(ctx, delay) {
			return nil
		}
	}
	defer conn.Close()
	if !o.udp {
		go supervise(ctx, o, c)
	}
	stop := context.AfterFunc(ctx, func() { conn.Close() })
	defer stop()
	log.Println("Zwift UDP •", addr)
	buf := make([]byte, 65536)
	for {
		n, _, err := conn.ReadFrom(buf)
		if err != nil {
			return err
		}
		if r := c.filter(packet(buf[:n])); r != empty {
			select {
			case tx <- r:
			case <-ctx.Done():
				return nil
			default: // Discard excess packets, never queue old telemetry.
			}
		}
	}
}
func player(data []byte, rider uint64) (Reading, error) { return new(session).decode(data, rider) }
func (s *session) decode(data []byte, rider uint64) (Reading, error) {
	s.cadence, s.speed = 0, 0
	var id uint64
	var r Reading
	bad := errors.New("hibás Zwift PlayerState")
	for len(data) > 0 {
		number, kind, n := protowire.ConsumeTag(data)
		if n < 0 || !number.IsValid() {
			return empty, bad
		}
		data = data[n:]
		switch number {
		case 1, 6, 9, 11, 12:
			if kind != protowire.VarintType {
				return empty, bad
			}
			v, k := protowire.ConsumeVarint(data)
			if k < 0 {
				return empty, bad
			}
			switch number {
			case 1:
				id = v
			case 6:
				s.speed = v
			case 9:
				s.cadence = v
			case 11:
				r[1] = float64(v)
			case 12:
				r[0] = float64(v)
			}
			data = data[k:]
		default:
			if kind == protowire.StartGroupType || kind == protowire.EndGroupType {
				return empty, bad
			}
			k := protowire.ConsumeFieldValue(number, kind, data)
			if k < 0 {
				return empty, bad
			}
			data = data[k:]
		}
	}
	if id == 0 || id != rider {
		return empty, bad
	}
	return r, nil
}

const base = "https://us-or-rly101.zwift.com"
const tokenURL = "https://secure.zwift.com/auth/realms/zwift/protocol/openid-connect/token"

type session struct {
	retryable                       bool
	speed, cadence                  uint64
	rate                            bool
	client                          *http.Client
	user, password, access, refresh string
	expires                         time.Time
	rider, world, stale             uint64
	retry                           int
}

var denied = errors.New("a Zwift elutasította a bejelentkezést")

func (s *session) request(ctx context.Context, path string, form url.Values) ([]byte, error) {
	s.retryable = false
	timeout := sec(10)
	if form != nil {
		timeout = sec(15)
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	var req *http.Request
	var err error
	if form != nil {
		req, err = http.NewRequestWithContext(ctx, "POST", tokenURL, strings.NewReader(form.Encode()))
		if err != nil {
			return nil, err
		}
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	} else {
		req, err = http.NewRequestWithContext(ctx, "GET", base+path, nil)
		if err != nil {
			return nil, err
		}
		req.Header.Set("Authorization", "Bearer "+s.access)
		req.Header.Set("Zwift-Api-Version", "2.6")
		if strings.HasPrefix(path, "/api/") {
			req.Header.Set("Accept", "application/json")
		}
	}
	res, err := s.client.Do(req)
	if err != nil {
		s.retryable = true
		return nil, err
	}
	defer res.Body.Close()
	code := res.StatusCode
	s.retryable = code == 429 || code >= 500
	switch {
	case code >= 200 && code < 300:
		data, err := io.ReadAll(io.LimitReader(res.Body, (4<<20)+1))
		if err != nil {
			s.retryable = true
			return nil, err
		}
		if len(data) > 4<<20 {
			return nil, errors.New("túl nagy Zwift válasz")
		}
		return data, nil
	case (code == 404 || code == 406) && form == nil:
		if code == 404 && strings.HasPrefix(path, "/relay/") {
			s.stale = s.world
		}
		return nil, nil
	case code == 429:
		s.rate = true
		s.retry = 0
		if str := res.Header.Get("Retry-After"); str != "" && strings.Trim(str, "0123456789") == "" {
			s.retry, _ = strconv.Atoi(str)
		}
	case form != nil && (code == 400 || code == 401 || code == 403):
		if s.refresh == "" {
			return nil, denied
		}
		s.refresh = ""
	case code == 401:
		s.expires = time.Time{}
	}
	return nil, fmt.Errorf("Zwift HTTP %d", code)
}
func (s *session) login(ctx context.Context) error {
	refresh := s.refresh != ""
	err := s.authenticate(ctx)
	if err != nil && refresh && ctx.Err() == nil {
		// Python retries with the password on a token-less or rejected refresh.
		s.refresh, s.rate, s.retry = "", false, 0
		return s.authenticate(ctx)
	}
	return err
}
func (s *session) authenticate(ctx context.Context) error {
	form := url.Values{"client_id": {"Zwift_Mobile_Link"}}
	if s.refresh == "" {
		form.Set("grant_type", "password")
		form.Set("username", s.user)
		form.Set("password", s.password)
	} else {
		form.Set("grant_type", "refresh_token")
		form.Set("refresh_token", s.refresh)
	}
	b, err := s.request(ctx, "", form)
	if err != nil {
		return err
	}
	var v struct {
		Access  string `json:"access_token"`
		Refresh string `json:"refresh_token"`
		Expires int    `json:"expires_in"`
	}
	if json.Unmarshal(b, &v) != nil || v.Access == "" {
		return errors.New("hiányzó Zwift token")
	}
	s.access, s.refresh = v.Access, v.Refresh
	if v.Expires == 0 {
		v.Expires = 3600
	}
	s.expires = time.Now().Add(sec(max(1, v.Expires-30)))
	return nil
}
func (s *session) lookup(ctx context.Context, path string, keys ...string) (uint64, error) {
	b, err := s.request(ctx, path, nil)
	if err != nil {
		return 0, err
	}
	var obj any
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.UseNumber()
	if dec.Decode(&obj) != nil {
		return 0, nil
	}
	if arr, ok := obj.([]any); ok && len(arr) > 0 {
		obj = arr[0]
	}
	m, _ := obj.(map[string]any)
	for _, key := range keys {
		if n, e := strconv.ParseUint(fmt.Sprint(m[key]), 10, 64); e == nil && n > 0 {
			return n, nil
		}
	}
	return 0, nil
}
func (s *session) poll(ctx context.Context) (Reading, error) {
	if !time.Now().Before(s.expires) {
		if err := s.login(ctx); err != nil {
			return empty, err
		}
	}
	var err error
	if s.rider == 0 {
		s.rider, err = s.lookup(ctx, "/api/profiles/me", "id")
		if err != nil {
			return empty, err
		}
		if s.rider == 0 {
			return empty, errors.New("hiányzó Zwift profil")
		}
	}
	path := fmt.Sprintf("/api/profiles/%d", s.rider)
	if s.world == 0 {
		if s.stale != 0 {
			w, e := s.lookup(ctx, path, "worldId", "world_id")
			if e != nil {
				return empty, e
			}
			previous := s.stale
			s.stale = 0
			if w == 0 || w == previous {
				return empty, nil
			}
			s.world = w
		} else {
			for _, p := range []string{path + "/activities?limit=1", path} {
				w, e := s.lookup(ctx, p, "worldId", "world_id")
				if e != nil {
					return empty, e
				}
				if w > 0 {
					s.world = w
					break
				}
			}
			if s.world == 0 {
				return empty, nil
			}
		}
	}
	b, err := s.request(ctx, fmt.Sprintf("/relay/worlds/%d/players/%d", s.world, s.rider), nil)
	if err != nil {
		return empty, err
	}
	if len(b) == 0 {
		s.world = 0
		return empty, nil
	}
	r, e := s.decode(b, s.rider)
	if e != nil {
		s.world = 0
		return empty, nil
	}
	return r, nil
}
