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
	for _, f := range g.Files {
		if !validName(f.Path) || !isHash(f.Token) || f.Size < 0 {
			return grants{}, errors.New("invalid offline authorization")
		}
	}
	return g, nil
}
func (a *Access) Grants() ([]Grant, error) { g, e := a.saved(); return g.Files, e }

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
	g := grants{Schema: 1, Scope: a.scope, Origin: origin, Files: []Grant{}}
	// Keep an already-approved file during a disagreement only if still
	// published and readable by this user. Never change its pinned token.
	accepted := map[string]Grant{}
	for _, known := range prev.Files {
		if a.Client.Has(known.Token) {
			accepted[known.Path] = known
		}
	}
	for _, x := range a.Client.Entries() {
		f := x.File
		accepted[f.Path] = Grant{f.Path, x.Token, f.Size, f.Modified}
	}
	for _, grant := range accepted {
		rel := filepath.FromSlash(native(grant.Path))
		st, e := protected(root, rel)
		if e != nil {
			if os.IsPermission(e) || os.IsNotExist(e) {
				continue
			}
			return 0, e
		}
		if !st.Mode().IsRegular() || st.Size() != grant.Size || stamp(st.ModTime()) != grant.Modified {
			continue
		}
		fd, e := checkedFile(root, rel, st)
		if e != nil {
			if os.IsPermission(e) || os.IsNotExist(e) {
				continue
			}
			return 0, e
		}
		fd.Close()
		g.Files = append(g.Files, grant)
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
	if !a.Client.Has(grant.Token) {
		return errors.New("approved version unavailable")
	}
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
