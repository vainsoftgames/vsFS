//go:build linux

package replica

import (
	"bytes"
	"crypto/tls"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"testing"
)

func TestLinuxFollowupConditionalHeartbeatOffline(t *testing.T) {
	base, cold := fixturePaths(t)
	cert, err := Key(filepath.Join(base, "client.key"), true)
	must(t, err)
	must(t, os.WriteFile(filepath.Join(cold, "selected"), []byte("synthetic heartbeat data"), 0600))
	a := start(t, base, cold, []string{"selected"}, []string{ID(cert)})
	b := start(t, base, cold, []string{"selected"}, []string{ID(cert)})
	c := client(t, cert, []string{a.id, b.id})
	etag := c.endpoints[0].etag
	manifest := bytes.Clone(a.store.current.Load().manifest)
	must(t, os.Rename(cold, cold+"-offline"))
	if a.store.Refresh(t.Context()) == nil {
		t.Fatal("missing synthetic source accepted")
	}
	request, err := http.NewRequestWithContext(t.Context(), http.MethodGet, c.endpoints[0].url+catalogPath, nil)
	must(t, err)
	request.Header.Set("If-None-Match", etag)
	response, err := c.endpoints[0].client.Do(request)
	must(t, err)
	body, err := io.ReadAll(response.Body)
	response.Body.Close()
	must(t, err)
	if response.StatusCode != http.StatusNotModified || response.Header.Get("ETag") != etag || len(body) != 0 {
		t.Fatalf("invalid conditional heartbeat: %s, tag=%q, bytes=%d", response.Status, response.Header.Get("ETag"), len(body))
	}
	if response.TLS == nil || response.TLS.Version != tls.VersionTLS13 || response.TLS.NegotiatedProtocol != "http/1.1" {
		t.Fatal("heartbeat did not use pinned TLS 1.3 HTTP/1.1 transport")
	}
	request.Header.Set("If-None-Match", "\"not-the-current-catalog\"")
	response, err = c.endpoints[0].client.Do(request)
	must(t, err)
	body, err = io.ReadAll(response.Body)
	response.Body.Close()
	must(t, err)
	if response.StatusCode != http.StatusOK || response.Header.Get("ETag") != etag || !bytes.Equal(body, manifest) {
		t.Fatal("offline server did not return the unchanged committed catalog")
	}
}

func TestLinuxFollowupASCIICanonicalAlias(t *testing.T) {
	base, cold := fixturePaths(t)
	must(t, os.Mkdir(filepath.Join(cold, "selected"), 0700))
	// Unicode NFC maps the Kelvin sign to ASCII K. The native spelling is
	// different even though the advertised path contains only ASCII bytes.
	must(t, os.WriteFile(filepath.Join(cold, "selected", "\u212A.txt"), []byte("Kelvin fixture"), 0600))
	a, _ := approvalFixture(t, base, cold, []string{"selected"}, 2)
	n, err := a.Enroll()
	must(t, err)
	if n != 1 {
		t.Fatalf("ASCII canonical path silently skipped native Unicode alias: approved %d files", n)
	}
	dest := filepath.Join(base, "recovered")
	must(t, a.Export("selected/K.txt", dest))
	content, err := os.ReadFile(dest)
	must(t, err)
	if string(content) != "Kelvin fixture" {
		t.Fatal("wrong recovered alias bytes")
	}
}

func TestLinuxFollowupASCIISelectionAmbiguity(t *testing.T) {
	base, cold := fixturePaths(t)
	must(t, os.WriteFile(filepath.Join(cold, "K.txt"), []byte("ASCII fixture"), 0600))
	must(t, os.WriteFile(filepath.Join(cold, "\u212A.txt"), []byte("Unicode fixture"), 0600))
	serverKey := filepath.Join(base, "provider.key")
	_, err := Key(serverKey, true)
	must(t, err)
	owner, err := Key(filepath.Join(base, "client.key"), true)
	must(t, err)
	store := filepath.Join(base, "store")
	must(t, os.Mkdir(store, 0700))
	s, err := Open(ServerConfig{Listen: "127.0.0.1:19000", KeyFile: serverKey, Clients: []string{ID(owner)},
		Cold: cold, Store: store, Include: []string{"K.txt"}, LimitMiB: 64, ReserveMiB: 16, PollSeconds: 15, Fixture: true})
	must(t, err)
	defer s.Close()
	if err := s.Refresh(t.Context()); err == nil {
		t.Fatal("ambiguous ASCII/Unicode canonical selection accepted")
	}
}
