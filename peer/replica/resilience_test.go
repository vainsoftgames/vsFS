package replica

import (
	"bytes"
	"context"
	"net/http"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

type slowTransport struct{ started, stopped atomic.Int32 }

func (s *slowTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	s.started.Add(1)
	<-r.Context().Done()
	s.stopped.Add(1)
	return nil, r.Context().Err()
}

func TestFourthServerAfterThreeSilentServers(t *testing.T) {
	base, cold := fixturePaths(t)
	cert, err := Key(filepath.Join(base, "client"), true)
	must(t, err)
	body := []byte("verified from the final copy")
	must(t, os.WriteFile(filepath.Join(cold, "file"), body, 0600))
	var targets []string
	for i := 0; i < 4; i++ {
		p := start(t, base, cold, []string{"file"}, []string{ID(cert)})
		targets = append(targets, p.id)
	}
	c := client(t, cert, targets)
	slow := new(slowTransport)
	for i := 0; i < 3; i++ {
		e := c.endpoints[i]
		e.client.CloseIdleConnections()
		e.client = &http.Client{Transport: slow}
	}
	begin := time.Now()
	b := make([]byte, len(body))
	token := c.Entries()[0].Token
	must(t, c.Read(token, 0, b))
	elapsed := time.Since(begin)
	if !bytes.Equal(b, body) || c.Stats().Failovers != 1 || slow.started.Load() != 3 || elapsed > 3*time.Second {
		t.Fatal("last copy unavailable", elapsed, c.Stats())
	}
	for until := time.Now().Add(time.Second); time.Now().Before(until) && slow.stopped.Load() != 3; {
		time.Sleep(time.Millisecond)
	}
	if slow.stopped.Load() != 3 {
		t.Fatal("outstanding slow reads left alive")
	}
	t.Log("three silent servers, verified fourth response after", elapsed)
	// An immediate second request skips the slow connections.
	got, err := c.fetch(digest(body), len(body), c.endpoints)
	must(t, err)
	if !bytes.Equal(body, got) || slow.started.Load() != 3 {
		t.Fatal("repeated bad endpoints")
	}
}

func TestSplitAndRemoval(t *testing.T) {
	base, cold := fixturePaths(t)
	cert, err := Key(filepath.Join(base, "client"), true)
	must(t, err)
	write := func(b string) { must(t, os.WriteFile(filepath.Join(cold, "name"), []byte(b), 0600)) }
	write("preserved")
	var targets []string
	var nodes []*provider
	for i := 0; i < 4; i++ {
		p := start(t, base, cold, []string{"name"}, []string{ID(cert)})
		nodes = append(nodes, p)
		targets = append(targets, p.id)
	}
	c := client(t, cert, targets)
	old := c.Entries()[0]
	write("different")
	for _, p := range nodes[2:] {
		must(t, p.store.Refresh(t.Context()))
	}
	must(t, c.Refresh())
	if c.Stats().Agreed != 0 || !c.Has(old.Token) {
		t.Fatal("split view", c.Stats())
	}
	a := nodes[0]
	a.stop(t)
	a.store.Close()
	a.store.release = func() {}
	cfg := a.store.config
	cfg.Include = []string{"not-created-yet"}
	other, err := Open(cfg)
	must(t, err)
	if n, _, _ := other.Status(); n != 0 {
		t.Fatal("old selection exposed")
	}
	if other.Refresh(context.Background()) == nil {
		t.Fatal("accepted missing selection")
	}
	other.Close()
	reopened, err := Open(a.store.config)
	must(t, err)
	defer reopened.Close()
	obj, err := reopened.blob(old.File.Hashes[0], old.File.Size)
	must(t, err)
	if string(obj) != "preserved" {
		t.Fatal("discarded previous selection after failed replacement")
	}
}
func TestAmbiguousParents(t *testing.T) {
	if Check(Manifest{Schema: 1, Files: []File{
		{Path: "Clients/a", Modified: 100, Hashes: []string{}},
		{Path: "clients/b", Modified: 200, Hashes: []string{}},
	}}) == nil {
		t.Fatal("ambiguous case-insensitive parents")
	}
	if Check(Manifest{Schema: 1}) == nil {
		t.Fatal("nil catalog")
	}
}
