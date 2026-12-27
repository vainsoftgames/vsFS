package replica

import (
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"
)

type Grant struct {
	Path, Token    string
	Size, Modified int64
}
type grants struct {
	Schema        int
	Scope, Origin string
	Files         []Grant
}
type Access struct {
	Config ClientConfig
	Client *Client
	scope  string
}

func OpenClient(cfg ClientConfig) (*Access, error) {
	if err := Disjoint(cfg.Cold, cfg.KeyFile, cfg.Index); err != nil {
		return nil, err
	}
	if err := localPrivate(filepath.Dir(cfg.Index)); err != nil {
		return nil, err
	}
	if e := requirePersistent(cfg.Fixture, filepath.Dir(cfg.Index), filepath.Dir(cfg.KeyFile)); e != nil {
		return nil, e
	}
	cert, e := Key(cfg.KeyFile, false)
	if e != nil {
		return nil, e
	}
	c, e := NewClient(cert, cfg.Servers, cfg.Fixture)
	if e != nil {
		return nil, e
	}
	return &Access{Config: cfg, Client: c, scope: scope(cfg, cert)}, nil
}
func scope(c ClientConfig, cert tls.Certificate) string {
	names := slices.Clone(c.Servers)
	slices.Sort(names)
	return sumJSON([]any{"vsFS client 1", ID(cert), c.Cold, names, c.Fixture})
}
func (a *Access) saved() (grants, error) {
	var g grants
	if err := load(a.Config.Index, MaxManifest, &g); err != nil {
		return g, err
	}
	if g.Schema != 1 || g.Scope != a.scope || !isHash(g.Origin) || len(g.Files) > MaxEntries {
		return grants{}, errors.New("different client, library or replica set")
	}
	seen := make(map[string]bool, len(g.Files))
	for _, f := range g.Files {
		name := folded(f.Path)
		if !validName(f.Path) || !isHash(f.Token) || f.Size < 0 || f.Size > int64(maxChunks)*Chunk ||
			f.Modified <= 0 || seen[name] {
			return grants{}, errors.New("invalid offline authorization")
		}
		seen[name] = true
	}
	return g, nil
}
func (a *Access) Grants() ([]Grant, error) { g, e := a.saved(); return g.Files, e }

// A token identifies the entire verified catalog entry, including metadata.
// Never take a saved output length (even zero) on trust.
func (c *Client) matches(g Grant) bool {
	loc, ok := c.current.Load().byToken[g.Token]
	f := loc.entry.File
	return ok && f.Path == g.Path && f.Size == g.Size && f.Modified == g.Modified && c.Has(g.Token)
}

// Enroll only after this client can open the file on the expected COLD
// filesystem. No file contents cross the client's link during enrollment.
func (a *Access) Enroll() (int, error) {
	c := a.Config
	prev, err := a.saved()
	if err != nil && !os.IsNotExist(err) {
		return 0, err
	}
	if err = a.Client.Refresh(); err != nil {
		return 0, err
	}
	if a.Client.Stats().Online < 2 {
		return 0, errors.New("two live replicas required for enrollment")
	}
	root, origin, err := openSource(c.Cold, c.Fixture)
	if err != nil {
		return 0, err
	}
	defer root.Close()
	if prev.Origin != "" && prev.Origin != origin {
		return 0, errors.New("original SMB share required")
	}
	// Opening CIFS can take longer than the heartbeat lifetime. Do not
	// replace local approvals with an empty set based on expired observations.
	if err = a.Client.refreshDue(false); err != nil {
		return 0, err
	}
	view := a.Client.current.Load()
	if a.Client.Stats().Online < 2 {
		return 0, errors.New("replicas became unavailable before enrollment")
	}
	g := grants{Schema: 1, Scope: a.scope, Origin: origin, Files: []Grant{}}
	// Consider a candidate and the previously approved version separately.
	// A stale majority must not displace the one remaining matching copy.
	type choices struct{ current, previous Grant }
	allowed := make(map[string]choices)
	for _, old := range prev.Files {
		if a.Client.matches(old) {
			allowed[old.Path] = choices{previous: old}
		}
	}
	for _, entry := range a.Client.Entries() {
		f := entry.File
		row := allowed[f.Path]
		row.current = Grant{f.Path, entry.Token, f.Size, f.Modified}
		allowed[f.Path] = row
	}
	names := newSourceNames(root)
	seen := make(map[string]bool)
	for name, row := range allowed {
		rel, e := names.resolve(name)
		if e != nil {
			if os.IsPermission(e) || os.IsNotExist(e) {
				continue
			}
			return 0, e
		}
		st, e := protected(root, rel)
		if e != nil {
			if os.IsPermission(e) || os.IsNotExist(e) {
				continue
			}
			return 0, e
		}
		if !st.Mode().IsRegular() {
			continue
		}
		for _, grant := range [...]Grant{row.current, row.previous} {
			if grant.Token == "" || st.Size() != grant.Size || stamp(st.ModTime()) != grant.Modified {
				continue
			}
			fd, e := checkedFile(root, rel, st)
			if e != nil {
				if os.IsPermission(e) || os.IsNotExist(e) {
					break
				}
				return 0, e
			}
			fd.Close()
			key := folded(name)
			if seen[key] || len(g.Files) >= MaxEntries {
				return 0, errors.New("ambiguous or oversized approval set")
			}
			seen[key] = true
			g.Files = append(g.Files, grant)
			break
		}
	}
	again, last, e := openSource(c.Cold, c.Fixture)
	if e != nil {
		return 0, e
	}
	again.Close()
	if last != origin {
		return 0, errors.New("SMB source changed during enrollment")
	}
	slices.SortFunc(g.Files, func(x, y Grant) int { return strings.Compare(x.Path, y.Path) })
	b, e := json.Marshal(g)
	if e != nil || len(b) > MaxManifest {
		return 0, errors.New("offline index too large")
	}
	if err = a.Client.refreshDue(false); err != nil {
		return 0, err
	}
	if view != a.Client.current.Load() || a.Client.Stats().Online < 2 {
		return 0, errors.New("replica membership or catalogs changed during enrollment, preserving previous approvals")
	}
	if e = saveAtomic(c.Index, b, 0600); e != nil {
		return 0, e
	}
	return len(g.Files), nil
}
func (a *Access) Export(name, dest string) error {
	catalog, err := a.Grants()
	if err != nil {
		return err
	}
	i := slices.IndexFunc(catalog, func(x Grant) bool { return x.Path == name })
	if i < 0 {
		return errors.New("file was never approved for this device")
	}
	grant := catalog[i]
	if !absolute(dest) || within(a.Config.Cold, dest) || dest == a.Config.Index || dest == a.Config.KeyFile {
		return errors.New("use a new local output path")
	}
	dir := filepath.Dir(dest)
	if err = localPrivate(dir); err != nil {
		return err
	}
	if _, e := os.Lstat(dest); !os.IsNotExist(e) {
		return errors.New("output path exists or cannot be checked")
	}
	if err = a.Client.Refresh(); err != nil {
		return err
	}
	if !a.Client.matches(grant) {
		return errors.New("approved version unavailable or inconsistent")
	}
	// Long exports can outlive the first heartbeat, even when the server is
	// healthy. Preserve the same freshness policy as the mounted client.
	a.Client.Watch()
	f, err := os.CreateTemp(dir, ".restore-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	defer f.Close()
	buf := make([]byte, min(int64(Chunk), grant.Size))
	for off := int64(0); off < grant.Size; {
		b := buf[:min(int64(len(buf)), grant.Size-off)]
		if err = a.Client.Read(grant.Token, off, b); err != nil {
			return err
		}
		n, err := f.Write(b)
		if err != nil {
			return err
		}
		if n != len(b) {
			return io.ErrShortWrite
		}
		off += int64(n)
	}
	if err = f.Sync(); err != nil {
		return err
	}
	if err = f.Close(); err != nil {
		return err
	}
	if err = os.Chtimes(f.Name(), time.Now(), time.Unix(0, grant.Modified)); err != nil {
		return err
	}
	if err = os.Link(f.Name(), dest); err != nil {
		return fmt.Errorf("save without replacing output: %w", err)
	}
	return nil
}
