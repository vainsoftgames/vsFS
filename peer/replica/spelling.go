package replica

import (
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"unicode/utf8"

	"golang.org/x/text/unicode/norm"
)

// The catalog uses NFC. A case-sensitive filesystem can store a different
// canonical spelling at each level of a path. Reuse each directory scan for
// one enrollment or refresh only, never as permission to open a file.
type sourceNames struct {
	root  *os.Root
	dirs  map[string]map[string]string
	count int
}

func newSourceNames(root *os.Root) *sourceNames {
	return &sourceNames{root: root, dirs: make(map[string]map[string]string)}
}
func (n *sourceNames) scan(parent string) (map[string]string, error) {
	if cached, ok := n.dirs[parent]; ok {
		return cached, nil
	}
	var expected os.FileInfo
	var err error
	if parent == "." {
		expected, err = n.root.Stat(".")
	} else {
		expected, err = protected(n.root, parent)
	}
	if err != nil {
		return nil, err
	}
	if !expected.IsDir() {
		return nil, errors.New("expected a source directory")
	}
	d, err := n.root.Open(parent)
	if err != nil {
		return nil, err
	}
	defer d.Close()
	actual, err := d.Stat()
	if err != nil || !os.SameFile(actual, expected) {
		return nil, errors.New("directory changed during name lookup")
	}
	names := make(map[string]string)
	for {
		block, e := d.ReadDir(256)
		if e != nil && !errors.Is(e, io.EOF) {
			return nil, e
		}
		for _, entry := range block {
			raw := entry.Name()
			if !utf8.ValidString(raw) {
				continue
			}
			canonical := norm.NFC.String(raw)
			if prev, ok := names[canonical]; ok && prev != raw {
				names[canonical] = "" // ambiguous, including an exact NFC spelling
				continue
			}
			if n.count >= 3*MaxEntries {
				return nil, errors.New("too many names for canonical lookup")
			}
			n.count++
			names[canonical] = raw
		}
		if errors.Is(e, io.EOF) {
			break
		}
	}
	n.dirs[parent] = names
	return names, nil
}

func (n *sourceNames) resolve(name string) (string, error) {
	if !validName(name) {
		return "", errors.New("invalid catalog name")
	}
	parent := "."
	for _, part := range strings.Split(name, "/") {
		// A Unicode native component can normalize to ASCII (for example
		// the Kelvin sign to K). Check aliases even for an ASCII wire path.
		names, err := n.scan(parent)
		if err != nil {
			return "", err
		}
		spelling, found := names[part]
		if !found {
			return "", os.ErrNotExist
		}
		if spelling == "" {
			return "", errors.New("ambiguous canonical source name")
		}
		part = spelling
		parent = filepath.Join(parent, part)
	}
	return parent, nil
}
