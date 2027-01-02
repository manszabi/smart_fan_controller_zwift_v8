//go:build !windows && (!linux || !(amd64 || arm64 || arm || 386 || riscv64))

package main

import "errors"

func openStick() (usbStick, error) {
	return nil, errors.New("ezen a rendszeren nem támogatott az ANT+ USB")
}
