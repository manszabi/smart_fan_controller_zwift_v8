package main

import (
	"context"
	"embed"
	"encoding/binary"
	"fmt"
	"github.com/lxn/win"
	"golang.org/x/sys/windows"
	"log"
	"maps"
	"math/bits"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"syscall"
	"time"
	"unicode/utf16"
	"unsafe"
)

//go:embed sounds/*.wav
var sounds embed.FS
var user32 = windows.NewLazySystemDLL("user32.dll")
var fill = user32.NewProc("FillRect")

func wide(s string) *uint16 { ptr, _ := windows.UTF16PtrFromString(s); return ptr }
func credential(user string) string {
	adv := windows.NewLazySystemDLL("advapi32.dll")
	var entry *struct {
		Flags, Kind     uint32
		Target, Comment *uint16
		Written         windows.Filetime
		Size            uint32
		Blob            *uint16
	}
	key := wide("SmartFanController/Zwift/" + strings.ToLower(strings.TrimSpace(user)))
	ok, _, _ := adv.NewProc("CredReadW").Call(uintptr(unsafe.Pointer(key)), 1, 0, uintptr(unsafe.Pointer(&entry)))
	if ok == 0 {
		return ""
	}
	defer adv.NewProc("CredFree").Call(uintptr(unsafe.Pointer(entry)))
	if entry.Blob == nil || entry.Size%2 != 0 {
		return ""
	}
	return string(utf16.Decode(unsafe.Slice(entry.Blob, entry.Size/2)))
}
func running(name string) (bool, error) {
	snapshot, err := windows.CreateToolhelp32Snapshot(windows.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return false, err
	}
	defer windows.CloseHandle(snapshot)
	var p windows.ProcessEntry32
	p.Size = uint32(unsafe.Sizeof(p))
	for err = windows.Process32First(snapshot, &p); err == nil; err = windows.Process32Next(snapshot, &p) {
		if strings.EqualFold(windows.UTF16ToString(p.ExeFile[:]), name) {
			return true, nil
		}
	}
	if err == windows.ERROR_NO_MORE_FILES {
		err = nil
	}
	return false, err
}

//go:embed zwift-launch.ps1
var launchScript string

func clickLauncher(ctx context.Context) bool {
	ctx, cancel := context.WithTimeout(ctx, sec(5))
	defer cancel()
	ps := filepath.Join(os.Getenv("SystemRoot"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
	if !filepath.IsAbs(ps) {
		return false
	}
	task := exec.CommandContext(ctx, ps, "-NoProfile", "-NonInteractive", "-Command", launchScript)
	task.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: windows.CREATE_NO_WINDOW}
	task.Env = publicEnv()
	return task.Run() == nil
}
func publicEnv() []string {
	var env []string
	for _, pair := range os.Environ() {
		key, _, _ := strings.Cut(pair, "=")
		if !strings.EqualFold(key, "ZWIFT_PASSWORD") {
			env = append(env, pair)
		}
	}
	return env
}
func monitor(ctx context.Context, c *Config, cmd chan<- int, hud bool) {
	seen, _ := running("ZwiftApp.exe")
	launching := false
	if !seen && c.Data["zwift_auto_launch"] == true {
		launching, _ = running("ZwiftLauncher.exe")
		if !launching {
			paths := []string{c.text("zwift_launcher_path")}
			if paths[0] == "" {
				for _, k := range []string{"ProgramFiles(x86)", "ProgramFiles"} {
					paths = append(paths, filepath.Join(os.Getenv(k), "Zwift", "ZwiftLauncher.exe"))
				}
			}
			for _, p := range paths {
				if filepath.IsAbs(p) && strings.EqualFold(filepath.Base(p), "ZwiftLauncher.exe") {
					task := exec.Command(p)
					task.Env = publicEnv()
					if task.Start() == nil {
						go task.Wait()
						launching = true
						break
					}
				}
			}
		}
	}
	grace := time.Now()
	clicked := false
	closeOnExit := c.HUD.Exit && hud
	for ctx.Err() == nil && (launching || closeOnExit) {
		current, err := running("ZwiftApp.exe")
		if err == nil {
			switch {
			case current:
				seen = true
				launching = false
			case seen && closeOnExit:
				cmd <- quit
				return
			case launching:
				if !clicked {
					clicked = clickLauncher(ctx)
				}
				if time.Since(grace) >= sec(300) {
					launching = false
					grace = time.Now()
				}
			case time.Since(grace) >= sec(300):
				cmd <- quit
				return
			}
		}
		interval := 10
		if launching {
			interval = 3
		}
		if !waitFor(ctx, sec(interval)) {
			return
		}
	}
}

type prefs struct {
	X, Y   int32
	Sound  bool
	Volume float64
}

func (p prefs) play(name string) {
	if !p.Sound || p.Volume <= 0 {
		return
	}
	go func() {
		b, e := sounds.ReadFile("sounds/" + name + ".wav")
		if e != nil || len(b) < 44 {
			return
		}
		for i := 44; i+1 < len(b); i += 2 {
			v := int16(binary.LittleEndian.Uint16(b[i:]))
			binary.LittleEndian.PutUint16(b[i:], uint16(int16(float64(v)*p.Volume)))
		}
		windows.NewLazySystemDLL("winmm.dll").NewProc("PlaySoundW").Call(uintptr(unsafe.Pointer(&b[0])), 0, 6)
		runtime.KeepAlive(b)
	}()
}
func color(v uint32) win.COLORREF { return win.COLORREF(bits.ReverseBytes32(v) >> 8) }
func tile(dc win.HDC, x, y, w, h int32, bg, fg uint32, text string, size int32) {
	r := win.RECT{Left: x, Top: y, Right: x + w, Bottom: y + h}
	brush := win.CreateBrushIndirect(&win.LOGBRUSH{LbColor: color(bg)})
	fill.Call(uintptr(dc), uintptr(unsafe.Pointer(&r)), uintptr(brush))
	win.DeleteObject(win.HGDIOBJ(brush))
	if text == "" {
		return
	}
	lf := win.LOGFONT{LfHeight: -size, LfWeight: 700, LfQuality: 5}
	copy(lf.LfFaceName[:], utf16.Encode([]rune("Segoe UI")))
	font := win.CreateFontIndirect(&lf)
	old := win.SelectObject(dc, win.HGDIOBJ(font))
	win.SetBkMode(dc, 1)
	win.SetTextColor(dc, color(fg))
	win.DrawTextEx(dc, wide(text), -1, &r, win.DT_CENTER|win.DT_VCENTER|win.DT_SINGLELINE, nil)
	win.SelectObject(dc, old)
	win.DeleteObject(win.HGDIOBJ(font))
}

const hudW, hudH = 390, 174

func sensorLabel(source string, fresh bool) string {
	if source == "" {
		return "--"
	}
	state := "FAIL"
	if fresh {
		state = "OK"
	}
	name := map[string]string{"ble": "BLE", "antplus": "ANT+", "zwiftudp": "ZWIFT"}[source]
	return name + " " + state
}
func (p prefs) changes(c *Config, prev, d Display) {
	if prev.Decided && d.Level != prev.Level {
		switch {
		case d.Level == 0:
			p.play("zone_standby")
		case d.Level > prev.Level:
			p.play("zone_up")
		default:
			p.play("zone_down")
		}
	}
	if prev.Connected != d.Connected || prev.PinFailed != d.PinFailed {
		if d.Connected {
			p.play("sensor_reconnect")
		} else {
			p.play("sensor_dropout")
		}
	}
	for _, src := range []string{"ble", "antplus", "zwiftudp"} {
		alive := func(v Display) bool {
			for i, s := range c.Sensors {
				if s.Source == src && !v.Fresh[i] {
					return false
				}
			}
			return true
		}
		if alive(prev) == alive(d) {
			continue
		}
		if src == "zwiftudp" {
			if alive(d) {
				p.play("zwift_connect")
			} else {
				p.play("zwift_disconnect")
			}
		} else if alive(d) {
			p.play("sensor_reconnect")
		} else {
			p.play("sensor_dropout")
		}
	}
	if d.Writes != prev.Writes && prev.Writes != 0 {
		p.play("fan_tx")
	}
}

func draw(hwnd win.HWND, d Display, dry bool, cfg *Config, sent time.Time) {
	screen := win.GetDC(hwnd)
	dc := win.CreateCompatibleDC(screen)
	bitmap := win.CreateCompatibleBitmap(screen, hudW, hudH)
	old := win.SelectObject(dc, win.HGDIOBJ(bitmap))
	const dark = 0x100f16
	accent := []uint32{0xb8a5ee, 0x88dada, 0xffbb65, 0xff777b}[d.Level]
	mode, ble := status(d, dry)
	tile(dc, 0, 0, hudW, hudH, dark, 0, "", 0)
	tile(dc, 8, 8, 105, 23, accent, dark, "SMART FAN", 15)
	tile(dc, 117, 8, 233, 23, 0x282534, 0xf5ebff, "GO    /    "+ble+"    /    "+mode, 14)
	tile(dc, 354, 8, 28, 23, 0xf69090, dark, "×", 21)
	tile(dc, 8, 34, 132, 62, dark, 0xffbd70, value(d.Power)+" W", 31)
	tile(dc, 142, 34, 135, 62, dark, 0xf994a8, value(d.HR)+" bpm", 26)
	label := fmt.Sprintf("Z%d", d.Level)
	if !d.Decided {
		label = "--"
	} else if d.Countdown > 0 {
		label += fmt.Sprintf("  %ds", d.Countdown)
	}
	tile(dc, 280, 38, 102, 54, accent, dark, label, 21)
	for i, label := range []string{"AUTO", "ZÓNA 0", "ZÓNA 1", "ZÓNA 2", "ZÓNA 3"} {
		bg, fg := uint32(0x342f43), uint32(0xd5c8ec)
		if i == 0 && !d.Manual || d.Decided && i == d.Level+1 {
			bg, fg = accent, dark
		}
		tile(dc, 8+int32(i)*76, 100, 70, 37, bg, fg, label, 15)
	}
	tx := "TX --"
	if !sent.IsZero() {
		tx = fmt.Sprintf("TX %.0f s", time.Since(sent).Seconds())
	}
	tile(dc, 8, 141, 132, 25, 0x282534, 0xffbd70, "P "+sensorLabel(cfg.Sensors[0].Source, d.Fresh[0]), 13)
	tile(dc, 142, 141, 135, 25, 0x282534, 0xf994a8, "HR "+sensorLabel(cfg.Sensors[1].Source, d.Fresh[1]), 13)
	tile(dc, 280, 141, 102, 25, 0x282534, 0xd5c8ec, tx+"   ◢", 13)
	var rect win.RECT
	win.GetClientRect(hwnd, &rect)
	win.SetStretchBltMode(screen, win.HALFTONE)
	win.StretchBlt(screen, 0, 0, rect.Right, rect.Bottom, dc, 0, 0, hudW, hudH, win.SRCCOPY)
	win.SelectObject(dc, old)
	win.DeleteObject(win.HGDIOBJ(bitmap))
	win.DeleteDC(dc)
	win.ReleaseDC(hwnd, screen)
}
func hud(ctx context.Context, c *Config, o options, view <-chan Display, cmd chan<- int) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	p := prefs{50, 60, c.HUD.Sound, c.HUD.Volume}
	width, height := int32(hudW), int32(hudH)
	names := slices.Sorted(maps.Keys(c.HUD.Geometry))
	if len(names) > 0 {
		r := c.HUD.Geometry[names[len(names)-1]]
		p.X, p.Y = int32(r.X), int32(r.Y)
		width, height = max(width, int32(r.W)), max(height, int32(r.H))
	}
	opacity := c.HUD.Opacity
	point := uint64(uint32(p.X)) | uint64(uint32(p.Y))<<32
	monitor := user32.NewProc("MonitorFromPoint")
	mon, _, _ := monitor.Call(uintptr(point), 0)
	center := mon == 0
	if center {
		mon, _, _ = monitor.Call(0, 1)
	}
	var info win.MONITORINFO
	info.CbSize = uint32(unsafe.Sizeof(info))
	if win.GetMonitorInfo(win.HMONITOR(mon), &info) {
		area := info.RcWork
		width, height = min(width, area.Right-area.Left), min(height, area.Bottom-area.Top)
		if center {
			p.X, p.Y = (area.Left+area.Right-width)/2, (area.Top+area.Bottom-height)/2
		}
		p.X = max(area.Left, min(p.X, area.Right-width))
		p.Y = max(area.Top, min(p.Y, area.Bottom-height))
	}
	proc := syscall.NewCallback(func(h win.HWND, m uint32, w, l uintptr) uintptr {
		if m == win.WM_ENDSESSION && w != 0 {
			select {
			case cmd <- quit:
			default:
			}
			select {
			case <-drained:
			case <-time.After(4500 * time.Millisecond):
			}
			return 0
		}
		if m == win.WM_CLOSE {
			win.PostQuitMessage(0)
			return 0
		}
		if m == win.WM_ERASEBKGND {
			return 1
		}
		return win.DefWindowProc(h, m, w, l)
	})
	wc := win.WNDCLASSEX{LpfnWndProc: proc, HInstance: win.GetModuleHandle(nil), LpszClassName: wide("SmartFanGo")}
	wc.CbSize = uint32(unsafe.Sizeof(wc))
	wc.HCursor = win.LoadCursor(0, win.MAKEINTRESOURCE(32512))
	win.RegisterClassEx(&wc)
	h := win.CreateWindowEx(win.WS_EX_LAYERED|win.WS_EX_TOPMOST|win.WS_EX_TOOLWINDOW, wc.LpszClassName, wide("Smart Fan • Go"), win.WS_POPUP, p.X, p.Y, width, height, 0, 0, wc.HInstance, nil)
	if h == 0 {
		log.Println("HUD hiba, terminálos vezérlés aktív")
		return
	}
	defer win.DestroyWindow(h)
	user32.NewProc("SetLayeredWindowAttributes").Call(uintptr(h), 0, uintptr(opacity*255/100), 2)
	win.ShowWindow(h, win.SW_SHOWNOACTIVATE)
	win.SetTimer(h, 1, 150, 0)
	p.play("hud_startup")
	var msg win.MSG
	var sent time.Time
	d := Display{Power: missing, HR: missing}
loop:
	for win.GetMessage(&msg, 0, 0, 0) > 0 {
		x, y := int(int16(msg.LParam)), int(int16(msg.LParam>>16))
		var area win.RECT
		win.GetClientRect(h, &area)
		x, y = x*hudW/max(1, int(area.Right)), y*hudH/max(1, int(area.Bottom))
		switch msg.Message {
		case win.WM_TIMER:
			select {
			case <-ctx.Done():
				break loop
			case v := <-view:
				if v.Writes != d.Writes {
					sent = time.Now()
				}
				p.changes(c, d, v)
				d = v
			default:
			}
			draw(h, d, o.dry, c, sent)
		case win.WM_LBUTTONDOWN:
			if x >= hudW-22 && y >= hudH-22 {
				win.SendMessage(h, win.WM_SYSCOMMAND, win.SC_SIZE+8, 0)
				var r win.RECT
				win.GetWindowRect(h, &r)
				win.SetWindowPos(h, 0, 0, 0, max(hudW, r.Right-r.Left), max(hudH, r.Bottom-r.Top), win.SWP_NOMOVE|win.SWP_NOZORDER|win.SWP_NOACTIVATE)
				continue
			}
			if x >= 354 && y < 32 {
				break loop
			}
			if y >= 100 && y < 137 && x >= 8 && x < 382 {
				if (x-8)%76 < 70 && (d.Manual || x < 78) {
					cmd <- (x-8)/76 - 1
				}
			} else {
				win.SendMessage(h, win.WM_NCLBUTTONDOWN, 2, 0)
			}
		case win.WM_RBUTTONUP:
			menu := win.CreatePopupMenu()
			for i, label := range []string{"Automata", "Kézi mód", "Hang be / ki", "Halkabb", "Hangosabb", "Kilépés", "Átlátszóság +", "Átlátszóság –", "Zóna 0", "Zóna 1", "Zóna 2", "Zóna 3"} {
				flags := uintptr(0)
				if i >= 8 && !d.Manual {
					flags |= 1
				}
				if i == 0 && !d.Manual || i == 1 && d.Manual || i == 2 && p.Sound || i == 8+d.Level && d.Manual {
					flags |= 8
				}
				user32.NewProc("AppendMenuW").Call(uintptr(menu), flags, uintptr(i+1), uintptr(unsafe.Pointer(wide(label))))
			}
			var pt win.POINT
			win.GetCursorPos(&pt)
			n := win.TrackPopupMenu(menu, 0x102, pt.X, pt.Y, 0, h, nil)
			win.DestroyMenu(menu)
			switch n {
			case 1:
				cmd <- missing
			case 2:
				cmd <- d.Level
			case 3:
				p.Sound = !p.Sound
			case 4:
				p.Volume = max(0., p.Volume-.1)
			case 5:
				p.Volume = min(1., p.Volume+.1)
			case 6:
				break loop
			case 7, 8:
				if n == 7 {
					opacity = min(100, opacity+5)
				} else {
					opacity = max(20, opacity-5)
				}
				user32.NewProc("SetLayeredWindowAttributes").Call(uintptr(h), 0, uintptr(opacity*255/100), 2)
			case 9, 10, 11, 12:
				if d.Manual {
					cmd <- int(n) - 9
				}
			}
		default:
			win.TranslateMessage(&msg)
			win.DispatchMessage(&msg)
		}
	}
	if c.HUD.Save && !o.demo {
		var r win.RECT
		win.GetWindowRect(h, &r)
		var mon struct {
			info win.MONITORINFO
			name [32]uint16
		}
		mon.info.CbSize = uint32(unsafe.Sizeof(mon))
		win.GetMonitorInfo(win.MonitorFromWindow(h, 2), &mon.info)
		name := windows.UTF16ToString(mon.name[:])
		err := editSettings(o.file, func(doc map[string]any) error {
			hud, _ := doc["hud"].(map[string]any)
			if hud == nil {
				hud = map[string]any{}
				doc["hud"] = hud
			}
			hud["sound_enabled"], hud["sound_volume"], hud["opacity"] = p.Sound, p.Volume, opacity
			screens, _ := hud["window_geometry"].(map[string]any)
			if screens == nil {
				screens = map[string]any{}
				hud["window_geometry"] = screens
			}
			screens[name] = map[string]int32{"x": r.Left, "y": r.Top, "w": r.Right - r.Left, "h": r.Bottom - r.Top}
			return nil
		})
		if err != nil {
			log.Println("A HUD beállításait nem sikerült menteni.")
		}
	}
	p.play("hud_shutdown")
	select {
	case cmd <- quit:
	case <-ctx.Done():
	}
}
func desktop(ctx context.Context, c *Config, o options, view <-chan Display, cmd chan<- int) <-chan struct{} {
	done := make(chan struct{})
	if !o.dry {
		go monitor(ctx, c, cmd, !o.headless)
	}
	if !o.headless {
		go func() { defer close(done); hud(ctx, c, o, view, cmd) }()
	} else {
		close(done)
	}
	return done
}
