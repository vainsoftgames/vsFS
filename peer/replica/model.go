// Package replica maintains immutable copies of explicitly selected SMB files.
// This protocol is read-only. It never publishes a client edit or reads the
// regular peer-cache directory, pending writes or backup area.
package replica

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/netip"
	"os"
	"path"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"golang.org/x/text/cases"
	"golang.org/x/text/unicode/norm"
)

const (
	Chunk       = 4 << 20
	MaxManifest = 32 << 20
	MaxEntries  = 100000
	MaxReplicas = 4
	maxChunks   = 400000
)

type File struct {
	Path     string   `json:"path"`
	Size     int64    `json:"size"`
	Modified int64    `json:"modifiedNS"`
	Hashes   []string `json:"sha256"`
}
type Manifest struct {
	Schema int    `json:"schema"`
	Files  []File `json:"files"`
}
type ServerConfig struct {
	Listen      string   `json:"listen"`
	KeyFile     string   `json:"keyFile"`
	Clients     []string `json:"clients"`
	Cold        string   `json:"cold"`
	Store       string   `json:"store"`
	Include     []string `json:"include"`
	LimitMiB    int64    `json:"limitMiB"`
	ReserveMiB  int64    `json:"reserveMiB"`
	PollSeconds int      `json:"pollSeconds"`
	Fixture     bool     `json:"fixture,omitempty"`
}
type ClientConfig struct {
	KeyFile string   `json:"keyFile"`
	Cold    string   `json:"cold"`
	Index   string   `json:"index"`
	Servers []string `json:"servers"`
	Fixture bool     `json:"fixture,omitempty"`
}

func digest(b []byte) string { h := sha256.Sum256(b); return hex.EncodeToString(h[:]) }
func sumJSON(v any) string   { b, _ := json.Marshal(v); return digest(b) }
func (f File) Token() string { return sumJSON(f) }
func isHash(s string) bool {
	if len(s) != 64 || strings.ToLower(s) != s {
		return false
	}
	_, err := hex.DecodeString(s)
	return err == nil
}
func validName(s string) bool {
	if len(s) > 4095 || !utf8.ValidString(s) || !norm.NFC.IsNormalString(s) || path.IsAbs(s) || !filepath.IsLocal(filepath.FromSlash(s)) || path.Clean(s) != s {
		return false
	}
	for _, part := range strings.Split(s, "/") {
		if part == "" || len(part) > 255 || part[0] == '.' || strings.HasSuffix(part, " ") || strings.HasSuffix(part, ".") || strings.ContainsAny(part, "\\:*?\"<>|") {
			return false
		}
		for _, r := range part {
			if r < 32 || r == 127 {
				return false
			}
		}
		stem := strings.ToUpper(strings.TrimSpace(strings.SplitN(part, ".", 2)[0]))
		switch stem {
		case "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$":
			return false
		}
		if len(stem) == 4 && (strings.HasPrefix(stem, "COM") || strings.HasPrefix(stem, "LPT")) && stem[3] >= '0' && stem[3] <= '9' {
			return false
		}
	}
	return true
}
func folded(s string) string { return norm.NFC.String(cases.Fold().String(s)) }
func Decode(b []byte, out any) error {
	if !utf8.Valid(b) {
		return errors.New("invalid UTF-8")
	}
	decoder := json.NewDecoder(bytes.NewReader(b))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(out); err != nil {
		return err
	}
	if decoder.Decode(new(any)) != io.EOF {
		return errors.New("extra JSON content")
	}
	return nil
}
func load(path string, limit int64, out any) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	s, err := f.Stat()
	if err != nil || !s.Mode().IsRegular() || s.Size() > limit {
		return errors.New("invalid local file")
	}
	b, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil || int64(len(b)) != s.Size() {
		return errors.New("local file changed")
	}
	return Decode(b, out)
}
func LoadConfig(file string, out any) error { return load(file, 64<<10, out) }
func Check(m Manifest) error {
	if m.Schema != 1 || m.Files == nil || len(m.Files) > MaxEntries {
		return errors.New("unsupported manifest")
	}
	names := map[string]bool{}
	spelling := map[string]string{}
	prev := ""
	total := 0
	for _, f := range m.Files {
		if !validName(f.Path) || f.Path <= prev || f.Size < 0 || f.Size > int64(maxChunks)*Chunk || f.Modified <= 0 || len(f.Hashes) != int((f.Size+Chunk-1)/Chunk) || f.Hashes == nil {
			return errors.New("invalid file entry")
		}
		name := folded(f.Path)
		if _, ok := names[name]; ok {
			return errors.New("duplicate or overlapping filenames")
		}
		names[name] = true
		for raw := path.Dir(f.Path); raw != "."; raw = path.Dir(raw) {
			d := folded(raw)
			if old, found := spelling[d]; found && old != raw {
				return errors.New("ambiguous folder spelling")
			}
			spelling[d] = raw
			if names[d] {
				return errors.New("file used as a folder")
			}
			names[d] = false
		}
		total += len(f.Hashes)
		if total > maxChunks || len(names) > MaxEntries*3 {
			return errors.New("replica catalog too large")
		}
		for _, h := range f.Hashes {
			if !isHash(h) {
				return errors.New("invalid chunk digest")
			}
		}
		prev = f.Path
	}
	return nil
}
func Address(s string, fixture bool) error {
	a, err := netip.ParseAddrPort(s)
	if err != nil || a.String() != s || !a.Addr().Is4() || a.Port() < 1024 || (fixture && !a.Addr().IsLoopback()) || (!fixture && !a.Addr().IsPrivate()) {
		return errors.New("use a private IPv4 address and port 1024–65535, or loopback in fixtures")
	}
	return nil
}
func Targets(lines []string, fixture bool) ([]Target, error) {
	if len(lines) < 2 || len(lines) > MaxReplicas {
		return nil, errors.New("configure 2 to 4 replica servers")
	}
	pins := map[string]bool{}
	hosts := map[string]bool{}
	out := make([]Target, 0, len(lines))
	for _, line := range lines {
		host, pin, ok := strings.Cut(line, "@")
		bare, _, _ := net.SplitHostPort(host)
		if fixture {
			bare = host
		}
		if !ok || Address(host, fixture) != nil || !isHash(pin) || pins[pin] || hosts[bare] {
			return nil, errors.New("use distinct IP:port@publicID entries and unique server IDs")
		}
		pins[pin] = true
		hosts[bare] = true
		out = append(out, Target{host, pin})
	}
	return out, nil
}

type Target struct{ Address, ID string }

func absolute(s string) bool {
	return filepath.IsAbs(s) && filepath.Clean(s) == s && filepath.Dir(s) != s
}
func within(base, s string) bool {
	if runtime.GOOS == "windows" || runtime.GOOS == "darwin" {
		base = folded(base)
		s = folded(s)
	}
	rel, e := filepath.Rel(base, s)
	return e == nil && filepath.IsLocal(rel)
}
func Disjoint(paths ...string) error {
	for i, p := range paths {
		if !absolute(p) {
			return errors.New("use absolute non-root paths")
		}
		for _, other := range paths[:i] {
			if within(p, other) || within(other, p) {
				return errors.New("paths overlap")
			}
		}
	}
	return nil
}
func (c ServerConfig) validate() error {
	if err := Address(c.Listen, c.Fixture); err != nil {
		return err
	}
	if err := Disjoint(c.Cold, c.Store, c.KeyFile); err != nil {
		return err
	}
	if len(c.Include) < 1 || len(c.Include) > 1024 || len(c.Clients) < 1 || len(c.Clients) > 64 || c.LimitMiB < 4 || c.LimitMiB > 1<<31 || c.ReserveMiB < 1 || c.ReserveMiB > 1<<31 || c.PollSeconds < 5 || c.PollSeconds > 86400 {
		return errors.New("required selections, clients, storage limits or interval out of bounds")
	}
	unique := map[string]bool{}
	for _, id := range c.Clients {
		if !isHash(id) || unique[id] {
			return errors.New("invalid or duplicate client ID")
		}
		unique[id] = true
	}
	for i, x := range c.Include {
		if !validName(x) {
			return fmt.Errorf("invalid selected path %q", x)
		}
		for _, y := range c.Include[:i] {
			if strings.HasPrefix(folded(x)+"/", folded(y)+"/") || strings.HasPrefix(folded(y)+"/", folded(x)+"/") {
				return errors.New("overlapping selections")
			}
		}
	}
	return nil
}
func (c ServerConfig) scope() string {
	names := slices.Clone(c.Include)
	slices.Sort(names)
	return sumJSON([]any{"vsFS replica v1", c.Cold, c.Store, names, c.Fixture})
}
func stamp(t time.Time) int64    { return t.UnixNano() / 100 * 100 }
func sizeAt(f File, i int) int64 { return min(int64(Chunk), f.Size-int64(i)*Chunk) }
func saveAtomic(name string, data []byte, mode os.FileMode) error {
	folder := filepath.Dir(name)
	f, err := os.CreateTemp(folder, ".staging-*")
	if err != nil {
		return err
	}
	tmp := f.Name()
	defer os.Remove(tmp)
	if err = f.Chmod(mode); err == nil {
		_, err = f.Write(data)
	}
	if err == nil {
		err = f.Sync()
	}
	if closed := f.Close(); err == nil {
		err = closed
	}
	if err != nil {
		return err
	}
	if err = os.Rename(tmp, name); err != nil {
		return err
	}
	if runtime.GOOS != "windows" {
		d, err := os.Open(folder)
		if err != nil {
			return err
		}
		defer d.Close()
		return d.Sync()
	}
	return nil
}
