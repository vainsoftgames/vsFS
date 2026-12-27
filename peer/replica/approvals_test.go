package replica

import (
	"bytes"
	"context"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func approvalFixture(t *testing.T, root, cold string, include []string, count int) (*Access, []*provider) {
	t.Helper()
	cfg := ClientConfig{KeyFile: filepath.Join(root, "receiver.key"), Cold: cold, Index: filepath.Join(root, "received.json"), Fixture: true}
	cert, err := Key(cfg.KeyFile, true)
	must(t, err)
	var peers []*provider
	for range count {
		server := start(t, root, cold, include, []string{ID(cert)})
		peers = append(peers, server)
		cfg.Servers = append(cfg.Servers, server.id)
	}
	access, err := OpenClient(cfg)
	must(t, err)
	t.Cleanup(access.Client.Close)
	return access, peers
}

func TestApprovalMustMatchCatalog(t *testing.T) {
	root, cold := fixturePaths(t)
	payload := []byte("the whole file")
	must(t, os.WriteFile(filepath.Join(cold, "data"), payload, 0600))
	must(t, os.WriteFile(filepath.Join(cold, "empty"), nil, 0600))
	a, _ := approvalFixture(t, root, cold, []string{"data", "empty"}, 2)
	n, err := a.Enroll()
	must(t, err)
	if n != 2 {
		t.Fatal("expected two approvals")
	}
	g, err := a.saved()
	must(t, err)
	original := g.Files[0]
	publish := func() {
		b, err := json.Marshal(g)
		must(t, err)
		must(t, saveAtomic(a.Config.Index, b, 0600))
	}
	for _, edit := range []func(*Grant){
		func(grant *Grant) { grant.Size = 0 },
		func(grant *Grant) { grant.Size-- },
		func(grant *Grant) { grant.Size++ },
		func(grant *Grant) { grant.Modified += 100 },
		func(grant *Grant) { grant.Path = "other" },
		func(grant *Grant) { grant.Token = g.Files[1].Token },
	} {
		grant := original
		edit(&grant)
		g.Files[0] = grant
		publish()
		dest := filepath.Join(root, "blocked")
		if a.Export(grant.Path, dest) == nil {
			t.Fatal("accepted inconsistent grant", grant)
		}
		if _, err = os.Lstat(dest); !os.IsNotExist(err) {
			t.Fatal("a failed export created a destination")
		}
	}
	g.Files[0] = original
	publish()
	for _, name := range []string{"data", "empty"} {
		dest := filepath.Join(root, name)
		must(t, a.Export(name, dest))
		got, err := os.ReadFile(dest)
		must(t, err)
		expected, err := os.ReadFile(filepath.Join(cold, name))
		must(t, err)
		if !bytes.Equal(got, expected) {
			t.Fatal("restore mismatch", name)
		}
	}
}

func TestApprovedSurvivorOutranksStalePair(t *testing.T) {
	root, cold := fixturePaths(t)
	file := filepath.Join(cold, "selected")
	write := func(content string, seconds int64) {
		must(t, os.WriteFile(file, []byte(content), 0600))
		when := time.Unix(seconds, 100)
		must(t, os.Chtimes(file, when, when))
	}
	write("older", 1750000000)
	a, peers := approvalFixture(t, root, cold, []string{"selected"}, 4)
	for _, old := range peers[:2] {
		old.stop(t)
	}
	write("newer", 1750000030)
	for _, fresh := range peers[2:] {
		must(t, fresh.store.Refresh(t.Context()))
	}
	if n, err := a.Enroll(); err != nil || n != 1 {
		t.Fatal(n, err)
	}
	before, err := a.Grants()
	must(t, err)
	peers[3].stop(t)
	for _, p := range peers[:2] {
		listener, err := net.Listen("tcp4", p.store.config.Listen)
		must(t, err)
		ctx, cancel := context.WithCancel(t.Context())
		p.cancel = cancel
		go func() { p.done <- p.store.Serve(ctx, listener) }()
	}
	if n, err := a.Enroll(); err != nil || n != 1 {
		t.Fatal("lost still-readable survivor", n, err)
	}
	after, err := a.Grants()
	must(t, err)
	if after[0] != before[0] {
		t.Fatal("stale pair displaced approved version")
	}
	dest := filepath.Join(root, "confirmed")
	must(t, a.Export("selected", dest))
	got, err := os.ReadFile(dest)
	must(t, err)
	if string(got) != "newer" {
		t.Fatal("wrong survivor bytes")
	}
	must(t, os.Remove(file))
	if n, err := a.Enroll(); err != nil || n != 0 {
		t.Fatal("retained missing COLD file", n, err)
	}
}

func TestCanonicalSelectionsAndAmbiguity(t *testing.T) {
	root, cold := fixturePaths(t)
	const folder = "Me\u0301dia"
	const filename = "Me\u0301te\u0301o.txt"
	const canonical = "Média/Météo.txt"
	dir := filepath.Join(cold, folder)
	must(t, os.Mkdir(dir, 0700))
	must(t, os.WriteFile(filepath.Join(dir, filename), []byte("accent"), 0600))
	a, peers := approvalFixture(t, root, cold, []string{canonical}, 2)
	if n, err := a.Enroll(); err != nil || n != 1 {
		t.Fatal("nested Unicode enrollment", n, err)
	}
	dest := filepath.Join(root, "file")
	must(t, a.Export(canonical, dest))
	b, err := os.ReadFile(dest)
	must(t, err)
	if string(b) != "accent" {
		t.Fatal("wrong recovered content")
	}
	// APFS treats these names as identical. On Linux they may coexist.
	f, err := os.OpenFile(filepath.Join(dir, "Météo.txt"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if os.IsExist(err) {
		return
	}
	must(t, err)
	must(t, f.Close())
	if _, err = a.Enroll(); err == nil {
		t.Fatal("ambiguous approval accepted")
	}
	if err = peers[0].store.Refresh(t.Context()); err == nil {
		t.Fatal("ambiguous selector accepted")
	}
}

func TestRetiredChunkRemainsUntilLocalReadFinishes(t *testing.T) {
	root, cold := fixturePaths(t)
	file := filepath.Join(cold, "item")
	before := []byte("prior snapshot")
	must(t, os.WriteFile(file, before, 0600))
	_, servers := approvalFixture(t, root, cold, []string{"item"}, 2)
	s := servers[0].store
	old := s.current.Load()
	key := digest(before)
	must(t, os.WriteFile(file, []byte("next generation"), 0600))
	done := make(chan error, 1)
	// Hold an in-progress reader at the point between selecting a catalog
	// and loading its bytes. The new catalog is committed to disk first.
	s.readers.RLock()
	go func() { done <- s.Refresh(t.Context()) }()
	var saved generation
	for until := time.Now().Add(5 * time.Second); time.Now().Before(until); {
		if load(s.info(), MaxManifest*2, &saved) == nil && saved.Files.Files[0].Hashes[0] != key {
			break
		}
		time.Sleep(2 * time.Millisecond)
	}
	data, err := s.blob(key, old.allowed[key])
	protected := s.current.Load() == old
	s.readers.RUnlock()
	must(t, <-done)
	must(t, err)
	if !protected || !bytes.Equal(data, before) || len(saved.Files.Files) == 0 || saved.Files.Files[0].Hashes[0] == key {
		t.Fatal("retired a generation still being read")
	}
	if _, err := os.Stat(filepath.Join(s.blobs, key)); !os.IsNotExist(err) {
		t.Fatal("retired chunk not reclaimed")
	}
}
