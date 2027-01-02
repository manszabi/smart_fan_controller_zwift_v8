//go:build !windows

package main

import (
	"context"
	"os/exec"
)

func credential(string) string { return "" }
func desktop(context.Context, *Config, options, <-chan Display, chan<- int) <-chan struct{} {
	done := make(chan struct{})
	close(done)
	return done
}

func configureChild(*exec.Cmd, bool)            {}
func active() bool                              { return true }
func saveLogin(string, *Config, string, string) {}
func consoleClose(context.CancelFunc) func()    { return func() {} }

func workerConsole() {}
