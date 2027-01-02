//go:build !windows

package main

import (
	"context"
	"fmt"
)

func credential(string) string                                              { return "" }
func openStick() (usbStick, error)                                          { return nil, fmt.Errorf("a Go USB illesztő Windowsra készült") }
func desktop(context.Context, *Config, options, <-chan Display, chan<- int) {}
