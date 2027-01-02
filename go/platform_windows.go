package main

import (
	"context"
	"fmt"
	"golang.org/x/sys/windows"
	"log"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"syscall"
	"time"
	"unicode/utf16"
	"unsafe"
)

func active() bool { yes, e := running("ZwiftApp.exe"); return yes || e != nil }
func configureChild(cmd *exec.Cmd, separate bool) {
	if separate {
		cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NEW_CONSOLE}
	}
}
func editSettings(path string, edit func(map[string]any) error) error {
	lock, e := os.OpenFile(path+".lock", os.O_CREATE|os.O_RDWR, 0600)
	if e != nil {
		return e
	}
	defer lock.Close()
	start := time.Now()
	for {
		e = windows.LockFileEx(windows.Handle(lock.Fd()), windows.LOCKFILE_EXCLUSIVE_LOCK|windows.LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &windows.Overlapped{})
		if e == nil {
			break
		}
		if e != windows.ERROR_LOCK_VIOLATION || time.Since(start) >= 2*time.Second {
			return e
		}
		time.Sleep(25 * time.Millisecond)
	}
	return mergeSettings(path, edit)
}
func saveLogin(path string, c *Config, user, password string) {
	if password == "" || password != c.API.Password || os.Getenv("ZWIFT_PASSWORD") != "" || strings.ContainsRune(user, 0) {
		return
	}
	blob := utf16.Encode([]rune(password))
	defer clear(blob)
	cred := struct {
		Flags, Kind     uint32
		Target, Comment *uint16
		Written         windows.Filetime
		Size            uint32
		Blob            *uint16
		Persist, Count  uint32
		Attributes      uintptr
		Alias, Username *uint16
	}{Kind: 1, Target: wide("SmartFanController/Zwift/" + strings.ToLower(strings.TrimSpace(user))), Username: wide(strings.TrimSpace(user)), Persist: 2, Size: uint32(2 * len(blob)), Blob: &blob[0]}
	ok, _, _ := windows.NewLazySystemDLL("advapi32.dll").NewProc("CredWriteW").Call(uintptr(unsafe.Pointer(&cred)), 0)
	runtime.KeepAlive(cred)
	if ok == 0 || credential(user) != password {
		log.Println("A Zwift-jelszó mentése sikertelen, a JSON változatlan.")
		return
	}
	err := editSettings(path, func(doc map[string]any) error {
		api, _ := doc["zwift_api"].(map[string]any)
		name, _ := api["username"].(string)
		if api["password"] != password || name != c.API.Username {
			return fmt.Errorf("megváltozott a Zwift-fiók")
		}
		api["password"] = ""
		if name == "" {
			api["username"] = user
		}
		return nil
	})
	if err != nil {
		log.Println("A jelszó megmaradt a beállításfájlban.")
	}
}

var drained = make(chan struct{})

func urgentStop(cancel context.CancelFunc) {
	cancel()
	select {
	case <-drained:
	case <-time.After(4500 * time.Millisecond):
	}
}
func consoleClose(cancel context.CancelFunc) func() {
	handler := syscall.NewCallback(func(event uint32) uintptr {
		switch event {
		case 2, 5, 6:
			urgentStop(cancel)
			return 1
		}
		return 0
	})
	set := windows.NewLazySystemDLL("kernel32.dll").NewProc("SetConsoleCtrlHandler")
	if ok, _, _ := set.Call(handler, 1); ok == 0 {
		log.Println("A konzol bezárásának figyelése sikertelen.")
	}
	return func() { close(drained); set.Call(handler, 0) }
}

// Keep stdin on the parent pipe, but show output in the worker's own console.
func workerConsole() {
	if f, err := os.OpenFile("CONOUT$", os.O_WRONLY, 0); err == nil {
		os.Stdout = f
		log.SetOutput(f)
	}
}
