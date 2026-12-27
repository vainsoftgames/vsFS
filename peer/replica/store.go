package replica

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"golang.org/x/text/unicode/norm"
)

type generation struct {
	Scope, Origin string
	Selected      []string
	Updated       int64
	Files         Manifest
	Revisions     map[string]string
}
type snapshot struct {
	state    generation
	allowed  map[string]int64
	manifest []byte
	etag     string
}
type Store struct {
	config     ServerConfig
	cert       tls.Certificate
	dir, blobs string
	release    func()
	// A change to the selection immediately hides the old catalog, but a
	// failed first refresh must not delete its last complete generation.
	retired map[string]int64
	refresh sync.Mutex
	readers sync.RWMutex // protect chunk reads across a catalog switch
	current atomic.Pointer[snapshot]
	damaged sync.Map // failed reads request a verified repair on the next healthy refresh
}

func makeSnapshot(state generation) (*snapshot, error) {
	if err := Check(state.Files); err != nil {
		return nil, err
	}
	raw, err := json.Marshal(state.Files)
	if err != nil || len(raw) > MaxManifest {
		return nil, errors.New("manifest capacity exceeded")
	}
	m := &snapshot{state: state, manifest: raw, etag: digest(raw), allowed: make(map[string]int64)}
	for _, f := range state.Files.Files {
		for i, k := range f.Hashes {
			n := sizeAt(f, i)
			if old, ok := m.allowed[k]; ok && old != n {
				return nil, errors.New("invalid object size")
			}
			m.allowed[k] = n
		}
	}
	return m, nil
}
func (s *Store) Close()       { s.release() }
func (s *Store) info() string { return filepath.Join(s.dir, "manifest.v1") }
func (s *Store) Status() (files int, size int64, at int64) {
	if view := s.current.Load(); view != nil {
		files = len(view.state.Files.Files)
		at = view.state.Updated
		for _, n := range view.allowed {
			size += n
		}
	}
	return
}
func Open(c ServerConfig) (*Store, error) {
	if err := c.validate(); err != nil {
		return nil, err
	}
	if err := localPrivate(c.Store); err != nil {
		return nil, err
	}
	if err := requirePersistent(c.Fixture, c.Store, filepath.Dir(c.KeyFile)); err != nil {
		return nil, err
	}
	cert, err := Key(c.KeyFile, false)
	if err != nil {
		return nil, err
	}
	if _, err = trust(cert, c.Clients, true); err != nil {
		return nil, err
	}
	release, err := exclusive(c.Store)
	if err != nil {
		return nil, err
	}
	ok := false
	defer func() {
		if !ok {
			release()
		}
	}()
	s := &Store{config: c, cert: cert, release: release, dir: c.Store, blobs: filepath.Join(c.Store, "chunks")}
	marker := filepath.Join(s.dir, ".vsfs-replica-v1")
	owner := sumJSON([]string{ID(cert), c.Store, c.Cold})
	if _, err = os.Lstat(marker); os.IsNotExist(err) {
		items, e := os.ReadDir(c.Store)
		if e != nil || len(items) != 0 {
			return nil, errors.New("initialize an empty, dedicated replica store")
		}
		if err = saveAtomic(marker, []byte(owner), 0600); err != nil {
			return nil, err
		}
	} else {
		b, e := os.ReadFile(marker)
		if e != nil || string(b) != owner {
			return nil, errors.New("replica store belongs to a different key or source")
		}
	}
	if err = os.Mkdir(s.blobs, 0700); err != nil && !os.IsExist(err) {
		return nil, err
	}
	if err = localPrivate(s.blobs); err != nil {
		return nil, err
	}
	if err = requirePersistent(c.Fixture, s.blobs); err != nil {
		return nil, err
	}
	var g generation
	if err = load(s.info(), MaxManifest*2, &g); err == nil {
		if !isHash(g.Origin) || !isHash(g.Scope) || g.Updated <= 0 {
			return nil, errors.New("invalid saved replica binding")
		}
		// A changed selection is not allowed to expose entries from a previous scope.
		if g.Scope != c.scope() {
			old, e := makeSnapshot(g)
			if e != nil {
				return nil, e
			}
			s.retired = old.allowed
			g.Files = Manifest{Schema: 1, Files: []File{}}
			g.Revisions = nil
			g.Updated = 0
		}
		snap, e := makeSnapshot(g)
		if e != nil {
			return nil, e
		}
		s.current.Store(snap)
	} else if !os.IsNotExist(err) {
		return nil, err
	}
	ok = true
	return s, nil
}

func (s *Store) blob(hash string, n int64) ([]byte, error) {
	if !isHash(hash) || n < 1 || n > Chunk {
		return nil, errors.New("invalid object")
	}
	name := filepath.Join(s.blobs, hash)
	info, err := os.Lstat(name)
	if err != nil || !info.Mode().IsRegular() || info.Size() != n {
		return nil, errors.New("missing replica chunk")
	}
	f, err := os.Open(name)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	before, err := f.Stat()
	if err != nil || !os.SameFile(info, before) {
		return nil, errors.New("object changed")
	}
	b := make([]byte, n)
	if _, err = io.ReadFull(f, b); err != nil || digest(b) != hash {
		return nil, errors.New("replica chunk failed verification")
	}
	return b, nil
}
func (s *Store) inventory(keep map[string]int64) (int64, error) {
	entries, e := os.ReadDir(s.blobs)
	if e != nil {
		return 0, e
	}
	var size int64
	for _, entry := range entries {
		name := entry.Name()
		if !isHash(name) && !strings.HasPrefix(name, ".staging-") {
			continue
		}
		i, e := entry.Info()
		if e != nil || !i.Mode().IsRegular() {
			return 0, errors.New("unexpected replica object")
		}
		if _, ok := keep[name]; ok {
			size += i.Size()
			continue
		}
		// Only regular objects from our private, marker-bound chunk directory.
		if e = os.Remove(filepath.Join(s.blobs, name)); e != nil {
			return 0, e
		}
	}
	return size, nil
}

func (s *Store) store(hash string, b []byte, used *int64) error {
	n := int64(len(b))
	prev := int64(0)
	name := filepath.Join(s.blobs, hash)
	if i, e := os.Lstat(name); e == nil {
		if !i.Mode().IsRegular() {
			return errors.New("unsafe object")
		}
		if _, e = s.blob(hash, n); e == nil {
			s.damaged.Delete(hash)
			return nil
		}
		prev = i.Size()
	}
	if *used+n-prev > s.config.LimitMiB<<20 {
		return errors.New("replica quota exceeded, last complete copy retained")
	}
	free, err := space(s.blobs)
	if err != nil || free-n < s.config.ReserveMiB<<20 {
		return errors.New("local free space reserve reached")
	}
	if err = saveAtomic(name, b, 0600); err != nil {
		return err
	}
	if _, err = s.blob(hash, n); err != nil {
		return err
	}
	s.damaged.Delete(hash)
	*used += n - prev
	return nil
}

// Root confinement also applies to selector components and recursive entries.
// Refuse aliases, links, devices and mount crossings. Never enumerate COLD
// beyond a selected folder, even for an empty or malformed selection.
func openSource(dir string, fixture bool) (*os.Root, string, error) {
	physical, err := filepath.EvalSymlinks(dir)
	if err != nil || !samePath(physical, dir) {
		return nil, "", errors.New("original COLD is missing or linked")
	}
	root, err := os.OpenRoot(dir)
	if err != nil {
		return nil, "", err
	}
	st, err := root.Stat(".")
	if err == nil {
		var id string
		if id, err = sourceID(dir, st, fixture); err == nil {
			return root, id, nil
		}
	}
	root.Close()
	return nil, "", err
}
func protected(root *os.Root, rel string) (os.FileInfo, error) {
	if !validName(norm.NFC.String(filepath.ToSlash(rel))) {
		return nil, errors.New("invalid source path")
	}
	prefix := "."
	var file os.FileInfo
	base, e := root.Stat(".")
	if e != nil {
		return nil, e
	}
	for _, part := range strings.Split(filepath.ToSlash(rel), "/") {
		prefix = filepath.Join(prefix, part)
		st, e := root.Lstat(prefix)
		if e != nil {
			return nil, e
		}
		if (!st.IsDir() && !st.Mode().IsRegular()) || !sameDevice(st, base) {
			return nil, errors.New("links, special files and nested volumes are unsupported")
		}
		file = st
	}
	return file, nil
}
func revision(st os.FileInfo) string {
	return sumJSON([]any{fileID(st), st.Size(), st.ModTime().UnixNano(), changeTime(st)})
}
func checkedFile(root *os.Root, rel string, expected os.FileInfo) (*os.File, error) {
	f, err := root.Open(rel)
	if err != nil {
		return nil, err
	}
	x, e := f.Stat()
	if e != nil || !x.Mode().IsRegular() || !os.SameFile(expected, x) || revision(x) != revision(expected) {
		f.Close()
		return nil, errors.New("source changed before copy")
	}
	return f, nil
}
func (s *Store) Refresh(ctx context.Context) error {
	s.refresh.Lock()
	defer s.refresh.Unlock()
	c := s.config
	root, origin, err := openSource(c.Cold, c.Fixture)
	if err != nil {
		return err
	}
	defer root.Close()
	prev := s.current.Load()
	keep := map[string]int64{}
	reuse := map[string]File{}
	if prev != nil {
		if origin != prev.state.Origin {
			return errors.New("unexpected COLD source, keeping previous generation")
		}
		keep = prev.allowed
		for _, f := range prev.state.Files.Files {
			reuse[f.Path] = f
		}
	}
	if s.retired != nil {
		keep = s.retired
	}
	used, err := s.inventory(keep)
	if err != nil {
		return err
	}
	committed := false
	defer func() {
		if !committed {
			_, _ = s.inventory(keep)
		}
	}()
	g := generation{Scope: c.scope(), Origin: origin, Selected: c.Include, Files: Manifest{Schema: 1, Files: []File{}}, Revisions: make(map[string]string)}
	visited := map[string]string{}
	var pieces int64
	var walk func(string) error
	walk = func(rel string) error {
		if err := ctx.Err(); err != nil {
			return err
		}
		name := norm.NFC.String(filepath.ToSlash(rel))
		if _, ok := visited[rel]; ok || len(visited) >= MaxEntries || !validName(name) {
			return errors.New("invalid or overlapping selection")
		}
		info, err := protected(root, rel)
		if err != nil {
			return err
		}
		ver := revision(info)
		visited[rel] = ver
		if info.IsDir() {
			d, e := root.Open(rel)
			if e != nil {
				return e
			}
			actual, e := d.Stat()
			if e != nil || !os.SameFile(info, actual) {
				d.Close()
				return errors.New("selected folder changed")
			}
			defer d.Close()
			for {
				block, e := d.ReadDir(128)
				if e != nil && !errors.Is(e, io.EOF) {
					return e
				}
				for _, entry := range block {
					if strings.HasPrefix(entry.Name(), ".") {
						continue
					}
					if err = walk(filepath.Join(rel, entry.Name())); err != nil {
						return err
					}
				}
				if errors.Is(e, io.EOF) {
					break
				}
			}
			return nil
		}
		if info.Size() < 0 || info.Size() > c.LimitMiB<<20 {
			return errors.New("selected file exceeds replica limit")
		}
		pieces += (info.Size() + Chunk - 1) / Chunk
		if pieces > maxChunks {
			return errors.New("selection exceeds manifest limit")
		}
		f, err := checkedFile(root, rel, info)
		if err != nil {
			return err
		}
		defer f.Close()
		record := File{Path: name, Size: info.Size(), Modified: stamp(info.ModTime()), Hashes: []string{}}
		if prior, ok := reuse[name]; ok && prev.state.Revisions[name] == ver && prior.Size == record.Size && prior.Modified == record.Modified {
			record = prior
			for i, hash := range record.Hashes {
				st, e := os.Lstat(filepath.Join(s.blobs, hash))
				_, damaged := s.damaged.Load(hash)
				if damaged || e != nil || !st.Mode().IsRegular() || st.Size() != sizeAt(record, i) {
					record.Hashes = nil
					break
				}
			}
		}
		if record.Hashes == nil || len(record.Hashes) == 0 && record.Size > 0 {
			record.Hashes = []string{}
			buf := make([]byte, min(int64(Chunk), record.Size))
			for left := record.Size; left > 0; {
				if err = ctx.Err(); err != nil {
					return err
				}
				b := buf[:min(left, int64(len(buf)))]
				if _, err = io.ReadFull(f, b); err != nil {
					return err
				}
				hash := digest(b)
				if err = s.store(hash, b, &used); err != nil {
					return err
				}
				record.Hashes = append(record.Hashes, hash)
				left -= int64(len(b))
			}
		}
		if after, e := f.Stat(); e != nil || revision(after) != ver {
			return errors.New("file changed during replication")
		}
		g.Files.Files = append(g.Files.Files, record)
		g.Revisions[name] = ver
		return nil
	}
	spellings := newSourceNames(root)
	for _, x := range c.Include {
		rel, e := spellings.resolve(x)
		if e != nil {
			return fmt.Errorf("selection %q: %w", x, e)
		}
		if err = walk(rel); err != nil {
			return fmt.Errorf("selection %q: %w", x, err)
		}
	}
	for rel, ver := range visited {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		st, e := protected(root, rel)
		if e != nil || revision(st) != ver {
			return errors.New("source changed while preparing replica")
		}
	}
	again, final, err := openSource(c.Cold, c.Fixture)
	if err != nil {
		return err
	}
	again.Close()
	if origin != final {
		return errors.New("source changed before commit")
	}
	slices.SortFunc(g.Files.Files, func(a, b File) int { return strings.Compare(a.Path, b.Path) })
	g.Updated = time.Now().Unix()
	next, err := makeSnapshot(g)
	if err != nil {
		return err
	}
	data, err := json.Marshal(g)
	if err != nil || len(data) > MaxManifest*2 {
		return errors.New("saved catalog too large")
	}
	if err = ctx.Err(); err != nil {
		return err
	}
	committed = true // rename may succeed before fsync reports a directory error
	if err = saveAtomic(s.info(), data, 0600); err != nil {
		return err
	}
	// Let requests that selected the previous snapshot finish loading
	// their chunks before inventory reclaims retired files. No SMB I/O
	// or writing to a slow network client occurs under this lock.
	s.readers.Lock()
	s.current.Store(next)
	s.readers.Unlock()
	s.retired = nil
	s.damaged.Range(func(key, value any) bool {
		if _, keep := next.allowed[key.(string)]; !keep {
			s.damaged.Delete(key)
		}
		return true
	})
	_, err = s.inventory(next.allowed)
	return err
}
