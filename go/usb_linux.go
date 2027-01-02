//go:build linux && (amd64 || arm64 || arm || 386 || riscv64)

package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"unsafe"

	"golang.org/x/sys/unix"
)

// Linux usbfs ABI from linux/usbdevice_fs.h and asm-generic/ioctl.h.
// The kernel releases interface 0 on close, including on process exit.
type stick struct {
	fd      int
	in, out byte
}
type bulkTransfer struct {
	endpoint, length, timeoutMS uint32
	data                        *byte
}

const (
	usbClaim = 0x8004550f
	usbBulk  = 0xc0005502 | unsafe.Sizeof(bulkTransfer{})<<16
)

// Read the bulk endpoints of interface 0, alternate setting 0. Never
// assume endpoint addresses based on the model or use a control endpoint.
func antEndpoints(desc []byte) (in, out byte, err error) {
	active := false
	for len(desc) >= 2 {
		n := int(desc[0])
		if n < 2 || n > len(desc) {
			break
		}
		switch desc[1] {
		case 2:
			active = false
		case 4:
			active = n >= 9 && desc[2] == 0 && desc[3] == 0
			in, out = 0, 0
		case 5:
			if active && n >= 7 && desc[3]&3 == 2 && desc[2]&0x0f != 0 {
				if desc[2]&128 != 0 {
					in = desc[2]
				} else {
					out = desc[2]
				}
				if in != 0 && out != 0 {
					return in, out, nil
				}
			}
		}
		desc = desc[n:]
	}
	return 0, 0, errors.New("hiányzó ANT+ USB végpont")
}

func openStick() (usbStick, error) {
	devices, err := filepath.Glob("/sys/bus/usb/devices/*")
	if err != nil {
		return nil, err
	}
	last := errors.New("ANT+ USB2/USB-m nem található")
	for _, path := range devices {
		attr := func(name string) string {
			b, _ := os.ReadFile(filepath.Join(path, name))
			return strings.TrimSpace(string(b))
		}
		if attr("idVendor") != "0fcf" {
			continue
		}
		if id := attr("idProduct"); id != "1008" && id != "1009" {
			continue
		}
		bus, err := strconv.Atoi(attr("busnum"))
		if err != nil {
			last = err
			continue
		}
		dev, err := strconv.Atoi(attr("devnum"))
		if err != nil {
			last = err
			continue
		}
		desc, err := os.ReadFile(filepath.Join(path, "descriptors"))
		if err != nil {
			last = err
			continue
		}
		in, out, err := antEndpoints(desc)
		if err != nil {
			last = err
			continue
		}
		fd, err := unix.Open(fmt.Sprintf("/dev/bus/usb/%03d/%03d", bus, dev), unix.O_RDWR|unix.O_CLOEXEC, 0)
		if err != nil {
			last = err
			continue
		}
		var iface uint32
		if _, _, e := unix.Syscall(unix.SYS_IOCTL, uintptr(fd), usbClaim, uintptr(unsafe.Pointer(&iface))); e != 0 {
			unix.Close(fd)
			last = e
			continue
		}
		return &stick{fd: fd, in: in, out: out}, nil
	}
	return nil, last
}
func (d *stick) close() { unix.Close(d.fd) }
func (d *stick) transfer(endpoint byte, b []byte) (int, error) {
	if len(b) == 0 {
		return 0, nil
	}
	t := bulkTransfer{uint32(endpoint), uint32(len(b)), 1500, &b[0]}
	n, _, e := unix.Syscall(unix.SYS_IOCTL, uintptr(d.fd), usbBulk, uintptr(unsafe.Pointer(&t)))
	runtime.KeepAlive(b)
	if e != 0 {
		return 0, e
	}
	return int(n), nil
}
func (d *stick) read(b []byte) (int, error) {
	n, err := d.transfer(d.in, b)
	if errors.Is(err, unix.ETIMEDOUT) {
		return 0, nil
	}
	return n, err
}
func (d *stick) write(b []byte) error {
	n, err := d.transfer(d.out, b)
	if err == nil && n != len(b) {
		return io.ErrShortWrite
	}
	return err
}
