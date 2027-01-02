package main

import (
	"fmt"
	"golang.org/x/sys/windows"
	"strings"
	"unsafe"
)

var winusb = windows.NewLazySystemDLL("winusb.dll")

type stick struct {
	file    windows.Handle
	handle  uintptr
	in, out byte
}

func (d *stick) close() {
	if d.handle != 0 {
		winusb.NewProc("WinUsb_Free").Call(d.handle)
	}
	windows.CloseHandle(d.file)
}
func openStick() (usbStick, error) {
	guid := windows.GUID{Data1: 0xa5dcbf10, Data2: 0x6530, Data3: 0x11d2, Data4: [8]byte{0x90, 0x1f, 0, 0xc0, 0x4f, 0xb9, 0x51, 0xed}}
	paths, err := interfaces(&guid)
	if err != nil {
		return nil, err
	}
	for _, path := range paths {
		id := strings.ToLower(path)
		if !strings.Contains(id, "vid_0fcf&pid_1008") && !strings.Contains(id, "vid_0fcf&pid_1009") {
			continue
		}
		p, err := windows.UTF16PtrFromString(path)
		if err != nil {
			return nil, err
		}
		file, err := windows.CreateFile(p, windows.GENERIC_READ|windows.GENERIC_WRITE, windows.FILE_SHARE_READ|windows.FILE_SHARE_WRITE, nil, windows.OPEN_EXISTING, windows.FILE_FLAG_OVERLAPPED, 0)
		if err != nil {
			return nil, err
		}
		d := &stick{file: file}
		ok, _, e := winusb.NewProc("WinUsb_Initialize").Call(uintptr(file), uintptr(unsafe.Pointer(&d.handle)))
		if ok == 0 {
			d.close()
			return nil, fmt.Errorf("WinUSB inicializálás: %w", e)
		}
		for i := 0; i < 16; i++ {
			var pipe struct {
				Kind     uint32
				ID       byte
				Size     uint16
				Interval byte
			}
			ok, _, _ = winusb.NewProc("WinUsb_QueryPipe").Call(d.handle, 0, uintptr(i), uintptr(unsafe.Pointer(&pipe)))
			if ok == 0 {
				break
			}
			if pipe.Kind != 2 {
				continue
			}
			if pipe.ID&128 != 0 {
				d.in = pipe.ID
			} else {
				d.out = pipe.ID
			}
			ms := uint32(1500)
			ok, _, e = winusb.NewProc("WinUsb_SetPipePolicy").Call(d.handle, uintptr(pipe.ID), 3, 4, uintptr(unsafe.Pointer(&ms)))
			if ok == 0 {
				d.close()
				return nil, e
			}
		}
		if d.in == 0 || d.out == 0 {
			d.close()
			return nil, fmt.Errorf("hiányzó WinUSB végpont")
		}
		return d, nil
	}
	return nil, fmt.Errorf("ANT+ USB2/USB-m nem található")
}
func (d *stick) read(b []byte) (int, error) {
	var n uint32
	ok, _, e := winusb.NewProc("WinUsb_ReadPipe").Call(d.handle, uintptr(d.in), uintptr(unsafe.Pointer(&b[0])), uintptr(len(b)), uintptr(unsafe.Pointer(&n)), 0)
	if ok == 0 && e != windows.ERROR_SEM_TIMEOUT {
		return 0, e
	}
	return int(n), nil
}
func (d *stick) write(b []byte) error {
	var n uint32
	ok, _, e := winusb.NewProc("WinUsb_WritePipe").Call(d.handle, uintptr(d.out), uintptr(unsafe.Pointer(&b[0])), uintptr(len(b)), uintptr(unsafe.Pointer(&n)), 0)
	if ok == 0 {
		return e
	}
	if int(n) != len(b) {
		return fmt.Errorf("hiányos ANT+ írás")
	}
	return nil
}

// Pass a null device ID so Configuration Manager enumerates all present devices.
func interfaces(guid *windows.GUID) ([]string, error) {
	cfg := windows.NewLazySystemDLL("cfgmgr32.dll")
	var size uint32
	code, _, _ := cfg.NewProc("CM_Get_Device_Interface_List_SizeW").Call(uintptr(unsafe.Pointer(&size)), uintptr(unsafe.Pointer(guid)), 0, 0)
	if code != 0 || size == 0 {
		return nil, fmt.Errorf("USB lista mérete: %d", code)
	}
	buf := make([]uint16, size)
	code, _, _ = cfg.NewProc("CM_Get_Device_Interface_ListW").Call(uintptr(unsafe.Pointer(guid)), 0, uintptr(unsafe.Pointer(&buf[0])), uintptr(size), 0)
	if code != 0 {
		return nil, fmt.Errorf("USB lista: %d", code)
	}
	var result []string
	start := 0
	for i, v := range buf {
		if v == 0 {
			if start == i {
				break
			}
			result = append(result, windows.UTF16ToString(buf[start:i]))
			start = i + 1
		}
	}
	return result, nil
}
