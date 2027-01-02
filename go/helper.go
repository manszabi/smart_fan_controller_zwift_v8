package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math"
	"net"
	"net/http"
	"os"
	"os/exec"
	"strings"
	"time"
)

// A worker never receives credentials on the command line. The pipe also
// closes when the controller terminates unexpectedly.
func supervise(ctx context.Context, o options, c *Config) {
	exe, err := os.Executable()
	if err != nil {
		log.Println(err)
		return
	}
	for ctx.Err() == nil {
		child := exec.CommandContext(ctx, exe, "--zwift-helper", "--settings", o.file)
		child.Stdout, child.Stderr = os.Stdout, os.Stderr
		configureChild(child, c.API.Separate)
		pipe, e := child.StdinPipe()
		if e != nil {
			log.Println(e)
			return
		}
		e = child.Run()
		pipe.Close()
		if ctx.Err() != nil {
			return
		}
		network := child.ProcessState != nil && child.ProcessState.ExitCode() == 75
		if e != nil && !network {
			log.Println("A Zwift segédprogram leállt. Az UDP-bemenet aktív marad.")
			return
		}
		for {
			if !waitFor(ctx, sec(10)) {
				return
			}
			if network || active() {
				break
			}
		}
	}
}
func waitFor(ctx context.Context, d time.Duration) bool {
	select {
	case <-ctx.Done():
		return false
	case <-time.After(d):
		return true
	}
}

type backoff struct{ network, limits int }

func (b *backoff) delay(rate bool, retry int) int {
	if rate {
		d := min(5<<b.limits, 60)
		b.limits = min(4, b.limits+1)
		return max(d, min(retry, 120))
	}
	b.network = min(b.network+1, 5)
	return min(30, 1<<b.network)
}
func (s *session) packet(r Reading, count int, now float64) map[string]any {
	return map[string]any{"power": r[0], "heartrate": r[1], "rider_id": s.rider, "cadence": math.RoundToEven(float64(s.cadence) * .00006), "speed_kmh": math.RoundToEven(float64(s.speed)/100000) / 10, "last_update": now, "timestamp": now, "total_packets": count}
}

var transient = errors.New("Zwift hálózati hiba")

func helper(ctx context.Context, c *Config, path string) error {
	go func() { io.Copy(io.Discard, os.Stdin); os.Exit(0) }()
	user, password := os.Getenv("ZWIFT_USERNAME"), os.Getenv("ZWIFT_PASSWORD")
	if user == "" {
		user = c.API.Username
	}
	user = strings.TrimSpace(user)
	if password == "" {
		password = c.API.Password
	}
	if password == "" && user != "" {
		password = credential(user)
	}
	if user == "" || password == "" {
		return errors.New("hiányzó Zwift bejelentkezési adatok")
	}
	s := session{user: user, password: password, client: &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
	// Login and profile retrieval have independent retry budgets.
	for stepIndex, step := range []func() error{
		func() error { return s.login(ctx) },
		func() error {
			var err error
			s.rider, err = s.lookup(ctx, "/api/profiles/me", "id")
			if err == nil && s.rider == 0 {
				return errors.New("hiányzó Zwift profil")
			}
			return err
		},
	} {
		var startup backoff
		for attempt := 1; ; attempt++ {
			err := step()
			if err == nil {
				break
			}
			if !s.retryable {
				return err
			}
			if attempt >= 12 {
				return transient
			}
			log.Println("Zwift bejelentkezés •", err)
			if !waitFor(ctx, sec(startup.delay(false, 0))) {
				return ctx.Err()
			}
			s.rate, s.retry = false, 0
		}
		if stepIndex == 0 {
			saveLogin(path, c, user, password)
		}
	}
	start := time.Now()
	for !active() {
		if time.Since(start) >= sec(300) || !waitFor(ctx, sec(10)) {
			return nil
		}
	}
	dest := net.JoinHostPort(c.text("zwift_udp_host"), fmt.Sprint(c.Data["zwift_udp_port"]))
	conn, err := net.Dial("udp", dest)
	if err != nil {
		return err
	}
	defer conn.Close()
	interval := time.Duration(c.API.Interval * float64(time.Second))
	checked := time.Now()
	count := 0
	var back backoff
	for ctx.Err() == nil {
		if time.Since(checked) >= sec(10) {
			if !active() {
				return nil
			}
			checked = time.Now()
		}
		start := time.Now()
		r, e := s.poll(ctx)
		delay := interval - time.Since(start)
		if e == nil {
			back = backoff{}
			if r != empty {
				count++
				packet, e := json.Marshal(s.packet(r, count, float64(time.Now().UnixNano())/1e9))
				if e != nil {
					return e
				}
				if _, e = conn.Write(packet); e != nil {
					log.Println("UDP •", e)
				}
				log.Printf("Zwift • %.0f W • %.0f bpm", r[0], r[1])
			}
		} else if errors.Is(e, denied) {
			return e
		} else {
			delay = sec(back.delay(s.rate, s.retry))
			s.rate, s.retry = false, 0
			log.Println("Zwift •", e, "várakozás", delay)
		}
		if !waitFor(ctx, delay) {
			return ctx.Err()
		}
	}
	return ctx.Err()
}
