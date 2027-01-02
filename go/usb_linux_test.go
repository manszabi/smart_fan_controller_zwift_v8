//go:build linux && (amd64 || arm64 || arm || 386 || riscv64)

package main

import "testing"

func TestANTEndpoints(t *testing.T) {
	desc := []byte{9, 4, 0, 0, 3, 255, 0, 0, 0, 7, 5, 0x81, 3, 64, 0, 0, 7, 5, 3, 2, 64, 0, 0, 7, 5, 0x82, 2, 64, 0, 0}
	for i := range desc {
		if _, _, err := antEndpoints(desc[:i]); err == nil {
			t.Fatal(i)
		}
	}
	if in, out, err := antEndpoints(desc); err != nil || in != 0x82 || out != 3 {
		t.Fatal(in, out, err)
	}
	desc[2] = 1
	if _, _, err := antEndpoints(desc); err == nil {
		t.Fatal("wrong interface")
	}
	if _, _, err := antEndpoints([]byte{0, 4}); err == nil {
		t.Fatal("zero length")
	}
}
