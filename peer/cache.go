package main

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"golang.org/x/text/unicode/norm"
)

const (
	piece    = 512 << 10
	maxRead  = 4 << 20
	maxIndex = 65536 // at most 32 GiB of live 512 KiB references
)

type version struct {
	relative              string
	size, modified, birth uint64 // timestamps in Windows FILETIME units
}
type key struct {
	file   [32]byte
	offset uint64
}
type record struct {
	version *version
	name    string
	pos     int64
	n       int
	hash    [32]byte
	whole   int // non-zero for a restored multi-piece Mac block
}
type catalog struct {
	cold, clean *os.Root
	mu          sync.RWMutex
	table       map[key]record
	ring        []key
	cursor      int
}

func (v version) valid(offset uint64, length int) bool {
	if length < 1 || length > maxRead || offset%piece != 0 || v.size > 1<<62 || offset >= v.size ||
		uint64(length) > v.size-offset || (length%piece != 0 && uint64(length) != v.size-offset) ||
		v.modified == 0 || v.birth == 0 || len(v.relative) == 0 || len(v.relative) > 4096 ||
		!utf8.ValidString(v.relative) || strings.ContainsAny(v.relative, "\\:\x00") {
		return false
	}
	for _, p := range strings.Split(v.relative, "/") {
		if p == "" || p[0] == '.' || p[len(p)-1] == ' ' || p[len(p)-1] == '.' {
			return false
		}
	}
	return true
}
func (v version) token() [32]byte {
	h := sha256.New()
	io.WriteString(h, "vsFS / published SMB generation / v1\x00")
	io.WriteString(h, norm.NFC.String(v.relative))
	h.Write([]byte{0})
	for _, n := range []uint64{v.size, v.modified, v.birth} {
		h.Write(binary.BigEndian.AppendUint64(nil, n))
	}
	return [32]byte(h.Sum(nil))
}

func objectName(name string) bool {
	if len(name) == 64 {
		if _, err := hex.DecodeString(name); err == nil {
			return true
		}
	}
	if !strings.HasPrefix(name, "obj-") || len(name) > 128 {
		return false
	}
	fields := strings.Split(name[4:], "-")
	if len(fields) != 5 {
		return false
	}
	for _, f := range fields {
		if f == "" || len(f) > 20 || strings.Trim(f, "0123456789") != "" {
			return false
		}
	}
	return true
}

// Only the local filesystem adapter can offer a clean object. The network
// has no path, directory, enumerate, write or upload operation. Hash the
// original SMB bytes here, independently of the later read of the cache.
func (c *catalog) learn(v version, off uint64, object string, data []byte) bool {
	if !v.valid(off, len(data)) || !objectName(object) {
		return false
	}
	c.remember(v, off, object, len(data), 0, func(i, n int) [32]byte { return sha256.Sum256(data[i : i+n]) })
	return true
}

func (c *catalog) remember(v version, off uint64, object string, total, whole int, digest func(int, int) [32]byte) {
	start := int64(0)
	if strings.HasPrefix(object, "obj-") {
		start = int64(off)
	}
	token := v.token()
	for i := 0; i < total; i += piece {
		n := min(piece, total-i)
		r := record{&v, object, start + int64(i), n, digest(i, n), whole}
		k := key{token, off + uint64(i)}
		c.mu.Lock()
		if _, found := c.table[k]; !found {
			if len(c.ring) == maxIndex {
				delete(c.table, c.ring[c.cursor])
				c.ring[c.cursor] = k
				c.cursor = (c.cursor + 1) % maxIndex
			} else {
				c.ring = append(c.ring, k)
			}
		}
		c.table[k] = r
		c.mu.Unlock()
	}
}

func ticks(t time.Time) uint64 {
	return uint64(t.Unix()+11644473600)*10000000 + uint64(t.Nanosecond()/100)
}
func (c *catalog) current(v *version) bool {
	// Re-open the published generation under the provider's current SMB
	// permissions. Do not read a byte of its contents or hydrate on a miss.
	f, err := c.cold.Open(filepath.FromSlash(nativeRelative(v.relative)))
	if err != nil {
		return false
	}
	defer f.Close()
	s, err := f.Stat()
	return err == nil && s.Mode().IsRegular() && v.size == uint64(s.Size()) &&
		v.modified == ticks(s.ModTime()) && v.birth == birthTime(s)
}

func (c *catalog) read(k key, n int) ([]byte, []byte) {
	if n < 1 || n > maxRead || k.offset%piece != 0 {
		return nil, nil
	}
	var refs [maxRead / piece]record
	c.mu.RLock()
	for i := 0; i < n; i += piece {
		r, ok := c.table[key{k.file, k.offset + uint64(i)}]
		if !ok || r.n != min(n-i, piece) {
			c.mu.RUnlock()
			return nil, nil
		}
		refs[i/piece] = r
	}
	c.mu.RUnlock()
	if !c.current(refs[0].version) {
		return nil, nil
	}
	data := make([]byte, n)
	hashes := make([]byte, 0, 32*((n+piece-1)/piece))
	var f *os.File
	var name string
	var whole []byte
	defer func() {
		if f != nil {
			f.Close()
		}
	}()
	for i := 0; i < n; i += piece {
		r := refs[i/piece]
		if name != r.name {
			if f != nil {
				f.Close()
				f = nil
			}
			s, err := c.clean.Lstat(r.name)
			if err != nil || !s.Mode().IsRegular() {
				return nil, nil
			}
			f, err = c.clean.Open(r.name)
			if err != nil {
				return nil, nil
			}
			actual, err := f.Stat()
			if err != nil || !actual.Mode().IsRegular() || !os.SameFile(s, actual) {
				return nil, nil
			}
			name = r.name
			whole = nil
			if r.whole > 0 {
				if actual.Size() != int64(r.whole) {
					return nil, nil
				}
				whole = make([]byte, r.whole)
				if _, err := f.ReadAt(whole, 0); err != nil || sha256.Sum256(whole) != r.hash {
					return nil, nil
				}
			}
		}
		b := data[i : i+r.n]
		if r.whole > 0 {
			if int(r.pos)+len(b) > len(whole) {
				return nil, nil
			}
			copy(b, whole[r.pos:])
			h := sha256.Sum256(b)
			hashes = append(hashes, h[:]...)
			continue
		}
		if _, err := f.ReadAt(b, r.pos); err != nil || sha256.Sum256(b) != r.hash {
			return nil, nil
		}
		hashes = append(hashes, r.hash[:]...)
	}
	return data, hashes
}

// Check the authenticated fill-time hashes before copying anything out.
// Previously learned local SMB digests always take precedence over a peer.
func (c *catalog) verify(k key, data, hashes []byte) bool {
	if len(data) == 0 || len(data) > maxRead || len(hashes) != 32*((len(data)+piece-1)/piece) {
		return false
	}
	for i := 0; i < len(data); i += piece {
		hash := sha256.Sum256(data[i:min(i+piece, len(data))])
		c.mu.RLock()
		local, ok := c.table[key{k.file, k.offset + uint64(i)}]
		c.mu.RUnlock()
		if ok && local.whole > 0 {
			start := i - int(local.pos)
			if start < 0 || start+local.whole > len(data) {
				return false
			}
			if local.pos == 0 && sha256.Sum256(data[start:start+local.whole]) != local.hash {
				return false
			}
		} else if ok && local.hash != hash {
			return false
		}
		if hash != [32]byte(hashes[i/piece*32:][:32]) {
			return false
		}
	}
	return true
}
