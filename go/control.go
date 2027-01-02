package main

import "math"

const missing = -1

type Reading [2]float64

var empty = Reading{missing, missing}

func single(role int, v float64) Reading { r := empty; r[role] = v; return r }

type sample struct {
	at    float64
	value int
}
type average struct {
	data []sample
	sum  int
	last float64
	seen bool
}

func (a *average) update(w Sensor, t, v float64) int {
	if a.seen && t-a.last >= float64(w.Timeout) {
		a.data = nil
		a.sum = 0
	}
	if v >= 0 {
		n := int(math.RoundToEven(v))
		a.last = t
		a.seen = true
		a.data = append(a.data, sample{t, n})
		a.sum += n
		for len(a.data) > w.Minimum && (len(a.data) > w.Capacity || t-a.data[0].at > float64(w.Seconds)) {
			a.sum -= a.data[0].value
			a.data = a.data[1:]
		}
	}
	if len(a.data) < w.Minimum {
		return missing
	}
	return int(math.RoundToEven(float64(a.sum) / float64(len(a.data))))
}

type Display struct {
	Fresh                               [2]bool
	Writes                              uint64
	PinFailed                           bool
	Power, HR, Level, Countdown         int
	Manual, Holding, Connected, Decided bool
}
type controller struct {
	cfg                                  *Config
	values                               [2]average
	level                                int
	manual, halved, decided, recalculate bool
	deadline                             float64
	pending                              int
}

func (c *controller) set(n int) { c.level = n; c.deadline = 0; c.halved = false }
func (c *controller) command(n int) {
	if n >= 0 && n <= 3 {
		c.manual = true
		c.decided = true
		c.set(n)
	} else if n == missing && c.manual {
		c.recalculate = true
		c.manual = false
		c.set(c.level)
	}
}
func (c *controller) propose(t float64, z int, immediate bool) {
	delay := float64(c.cfg.Global.Cooldown)
	if z >= c.level || delay == 0 || z == 0 && immediate || c.deadline != 0 && t >= c.deadline {
		c.set(z)
		return
	}
	if c.deadline == 0 {
		c.pending = c.level
		c.deadline = t + delay
	}
	if z == c.pending {
		return
	}
	left := c.deadline - t
	if z > c.pending && c.halved {
		c.deadline = t + min(2*left, delay)
		c.halved = false
	} else if !c.halved && (z == 0 || c.level-z >= 2) {
		c.deadline = t + left/2
		c.halved = true
	}
	c.pending = z
}
func zone(v, start, low, high int) int {
	switch {
	case v < 0:
		return missing
	case v == 0 || v < start:
		return 0
	case v <= low:
		return 1
	case v <= high:
		return 2
	default:
		return 3
	}
}
func (c *controller) step(t float64, r Reading) Display {
	p, h := c.cfg.Power, c.cfg.HR
	if c.cfg.Sensors[0].Source == "" || !(r[0] == 0 || r[0] >= float64(p.Min) && r[0] <= float64(p.Max)) {
		r[0] = missing
	}
	if c.cfg.Sensors[1].Source == "" || !(r[1] >= float64(h.Min) && r[1] <= float64(h.Max)) {
		r[1] = missing
	}
	w := c.values[0].update(c.cfg.Sensors[0], t, r[0])
	b := c.values[1].update(c.cfg.Sensors[1], t, r[1])
	hi := max(2, min(p.FTP*p.Z2/100, p.Max))
	pz, hz := zone(w, 1, min(max(1, p.FTP*p.Z1/100), hi-1), hi), zone(b, h.Rest, h.MaxHR*h.Z1/100, h.MaxHR*h.Z2/100)
	last := -1.
	if h.Mode == "hr_only" {
		pz = missing
	} else if c.values[0].seen {
		last = c.values[0].last
	}
	if h.Mode == "power_only" {
		hz = missing
	} else if c.values[1].seen {
		last = max(last, c.values[1].last)
	}
	// Ticks clear stale readings but cannot complete a cooldown without a new average.
	wake := c.recalculate || r[0] != missing && w != missing || r[1] != missing && b != missing
	c.recalculate = false
	fresh := func(i int) bool { return c.values[i].seen && t-c.values[i].last < float64(c.cfg.Sensors[i].Timeout) }
	silent := !(h.Mode != "hr_only" && fresh(0) || h.Mode != "power_only" && fresh(1))
	holding := false
	if !c.manual {
		if z := max(pz, hz); z >= 0 && wake {
			c.decided = true
			c.propose(t, z, p.Immediate && pz == 0 || h.Immediate && hz == 0)
		} else if silent {
			c.set(c.level)
			if last < 0 || t-last >= 1800 {
				c.set(0)
			} else {
				holding = c.level > 0
			}
		}
	}
	return Display{Fresh: [2]bool{fresh(0), fresh(1)}, Power: w, HR: b, Level: c.level, Decided: c.decided, Countdown: max(0, int(math.Ceil(c.deadline-t))), Manual: c.manual, Holding: holding}
}
