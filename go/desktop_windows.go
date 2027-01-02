package main

import (
	"context"
	"embed"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"github.com/lxn/win"
	"golang.org/x/sys/windows"
	"log"
	"math/bits"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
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
func monitor(ctx context.Context, c *Config, cmd chan<- int) {
	seen, _ := running("ZwiftApp.exe")
	launcher, _ := running("ZwiftLauncher.exe")
	if !seen && !launcher && c.Data["zwift_auto_launch"] == true {
		paths := []string{c.text("zwift_launcher_path")}
		if paths[0] == "" {
			for _, k := range []string{"ProgramFiles(x86)", "ProgramFiles"} {
				paths = append(paths, filepath.Join(os.Getenv(k), "Zwift", "ZwiftLauncher.exe"))
			}
		}
		for _, p := range paths {
			if filepath.IsAbs(p) && strings.EqualFold(filepath.Base(p), "ZwiftLauncher.exe") {
				task := exec.Command(p)
				if task.Start() == nil {
					go task.Wait()
					log.Println("Zwift • kattints a Let's Go gombra.")
					break
				}
			}
		}
	}
	for c.HUD.Exit {
		select {
		case <-ctx.Done():
			return
		case <-time.After(sec(3)):
		}
		current, e := running("ZwiftApp.exe")
		if e != nil {
			continue
		}
		if seen && !current {
			cmd <- quit
			return
		}
		seen = current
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
func draw(hwnd win.HWND, d Display, dry bool) {
	screen := win.GetDC(hwnd)
	dc := win.CreateCompatibleDC(screen)
	bitmap := win.CreateCompatibleBitmap(screen, 390, 146)
	old := win.SelectObject(dc, win.HGDIOBJ(bitmap))
	const dark = 0x100f16
	accent := []uint32{0xb8a5ee, 0x88dada, 0xffbb65, 0xff777b}[d.Level]
	mode, ble := status(d, dry)
	tile(dc, 0, 0, 390, 146, dark, 0, "", 0)
	tile(dc, 8, 8, 105, 23, accent, dark, "SMART FAN", 15)
	tile(dc, 117, 8, 233, 23, 0x282534, 0xf5ebff, "GO    /    "+ble+"    /    "+mode, 14)
	tile(dc, 354, 8, 28, 23, 0xf69090, dark, "×", 21)
	tile(dc, 8, 34, 132, 62, dark, 0xffbd70, value(d.Power)+" W", 31)
	tile(dc, 142, 34, 135, 62, dark, 0xf994a8, value(d.HR)+" bpm", 26)
	label := fmt.Sprintf("Z%d", d.Level)
	if d.Countdown > 0 {
		label += fmt.Sprintf("  %ds", d.Countdown)
	}
	tile(dc, 280, 38, 102, 54, accent, dark, label, 21)
	for i, label := range []string{"AUTO", "ZÓNA 0", "ZÓNA 1", "ZÓNA 2", "ZÓNA 3"} {
		bg, fg := uint32(0x342f43), uint32(0xd5c8ec)
		if i == 0 && !d.Manual || i == d.Level+1 {
			bg, fg = accent, dark
		}
		tile(dc, 8+int32(i)*76, 100, 70, 37, bg, fg, label, 15)
	}
	win.BitBlt(screen, 0, 0, 390, 146, dc, 0, 0, win.SRCCOPY)
	win.SelectObject(dc, old)
	win.DeleteObject(win.HGDIOBJ(bitmap))
	win.DeleteDC(dc)
	win.ReleaseDC(hwnd, screen)
}
func hud(ctx context.Context, c *Config, o options, view <-chan Display, cmd chan<- int) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	p := prefs{50, 60, c.HUD.Sound, c.HUD.Volume}
	for _, r := range c.HUD.Geometry {
		p.X, p.Y = int32(r.X), int32(r.Y)
		break
	}
	file := filepath.Join(filepath.Dir(o.file), "hud-go.json")
	if c.HUD.Save {
		if data, e := os.ReadFile(file); e == nil {
			json.Unmarshal(data, &p)
			p.Volume = max(0., min(p.Volume, 1.))
		}
	}
	point := uint64(uint32(p.X)) | uint64(uint32(p.Y))<<32
	if mon, _, _ := user32.NewProc("MonitorFromPoint").Call(uintptr(point), 0); mon == 0 {
		p.X, p.Y = 50, 60
	}
	proc := syscall.NewCallback(func(h win.HWND, m uint32, w, l uintptr) uintptr {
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
	h := win.CreateWindowEx(win.WS_EX_LAYERED|win.WS_EX_TOPMOST|win.WS_EX_TOOLWINDOW, wc.LpszClassName, wide("Smart Fan • Go"), win.WS_POPUP, p.X, p.Y, 390, 146, 0, 0, wc.HInstance, nil)
	if h == 0 {
		log.Println("HUD hiba, terminálos vezérlés aktív")
		return
	}
	defer win.DestroyWindow(h)
	user32.NewProc("SetLayeredWindowAttributes").Call(uintptr(h), 0, uintptr(c.HUD.Opacity*255/100), 2)
	win.ShowWindow(h, win.SW_SHOWNOACTIVATE)
	win.SetTimer(h, 1, 150, 0)
	p.play("hud_startup")
	var msg win.MSG
	d := Display{Power: missing, HR: missing}
loop:
	for win.GetMessage(&msg, 0, 0, 0) > 0 {
		x, y := int(int16(msg.LParam)), int(int16(msg.LParam>>16))
		switch msg.Message {
		case win.WM_TIMER:
			select {
			case <-ctx.Done():
				return
			case v := <-view:
				switch {
				case v.Holding && !d.Holding:
					p.play("sensor_dropout")
				case v.Level > d.Level:
					p.play("zone_up")
				case v.Level < d.Level && v.Level == 0:
					p.play("zone_standby")
				case v.Level < d.Level:
					p.play("zone_down")
				}
				d = v
			default:
			}
			draw(h, d, o.dry)
		case win.WM_LBUTTONDOWN:
			if x >= 354 && y < 32 {
				break loop
			}
			if y >= 100 && y < 137 && x >= 8 && x < 382 {
				if (x-8)%76 < 70 {
					cmd <- (x-8)/76 - 1
				}
			} else {
				win.SendMessage(h, win.WM_NCLBUTTONDOWN, 2, 0)
			}
		case win.WM_RBUTTONUP:
			menu := win.CreatePopupMenu()
			for i, label := range []string{"Automata", "Kézi mód", "Hang be / ki", "Halkabb", "Hangosabb", "Kilépés"} {
				user32.NewProc("AppendMenuW").Call(uintptr(menu), 0, uintptr(i+1), uintptr(unsafe.Pointer(wide(label))))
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
			}
		default:
			win.TranslateMessage(&msg)
			win.DispatchMessage(&msg)
		}
	}
	if c.HUD.Save {
		var r win.RECT
		win.GetWindowRect(h, &r)
		p.X, p.Y = r.Left, r.Top
		if data, e := json.Marshal(p); e == nil {
			os.WriteFile(file, data, 0600)
		}
	}
	p.play("hud_shutdown")
	cmd <- quit
}
func desktop(ctx context.Context, c *Config, o options, view <-chan Display, cmd chan<- int) {
	if !o.dry && c.uses("zwiftudp") {
		go monitor(ctx, c, cmd)
	}
	if !o.headless {
		go hud(ctx, c, o, view, cmd)
	}
}
