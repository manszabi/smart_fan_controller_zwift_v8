package main

import (
	"context"
	"io"
	"net/http"
	"strings"
	"testing"
	"time"
)

// No external requests or stored login data.
func TestRefreshAndChangedWorld(t *testing.T) {
	replies := []struct {
		path       string
		code       int
		body, form string
	}{
		{"/relay/worlds/2/players/42", 401, "", ""},
		{"token", 200, `{"error":"invalid_grant"}`, "refresh_token"},
		{"token", 200, `{"access_token":"second","expires_in":120}`, "password"},
		{"/relay/worlds/2/players/42", 404, "", ""},
		{"/api/profiles/42", 429, "", ""},
		{"/api/profiles/42", 200, `{"worldId":3}`, ""},
		{"/relay/worlds/3/players/42", 200, string([]byte{8, 42, 88, 150, 1, 96, 200, 1}), ""},
	}
	client := &http.Client{Transport: fakeHTTP(func(r *http.Request) (*http.Response, error) {
		if len(replies) == 0 {
			t.Fatal("extra request")
		}
		next := replies[0]
		replies = replies[1:]
		if next.form != "" {
			if r.URL.String() != tokenURL || r.FormValue("grant_type") != next.form {
				t.Fatal(next.path, r.URL)
			}
		} else if r.URL.String() != base+next.path || (len(replies) < 5 && r.Header.Get("Authorization") != "Bearer second") {
			t.Fatal(next.path, r.URL)
		}
		return &http.Response{StatusCode: next.code, Body: io.NopCloser(strings.NewReader(next.body)), Header: http.Header{"Retry-After": []string{"12"}}}, nil
	})}
	s := session{client: client, rider: 42, world: 2, access: "first", refresh: "old", expires: time.Now().Add(time.Minute)}
	ctx := context.Background()
	if _, e := s.poll(ctx); e == nil || !s.expires.IsZero() {
		t.Fatal("401")
	}
	if r, e := s.poll(ctx); e != nil || r != empty || s.stale != 2 || s.world != 0 {
		t.Fatal(e, r)
	}
	if _, e := s.poll(ctx); e == nil || !s.rate || s.retry != 12 || s.stale != 2 {
		t.Fatal("429", e)
	}
	if r, e := s.poll(ctx); e != nil || r != (Reading{200, 150}) || len(replies) != 0 || s.world != 3 || s.stale != 0 {
		t.Fatal(e, r)
	}
}
