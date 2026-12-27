package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
)

func TestRestoredMultiPiece(t *testing.T) {
	x := setup(t, false)
	file, err := os.Stat(filepath.Join(x.cold, x.v.relative))
	must(t, err)
	meta := file.Sys().(*syscall.Stat_t)
	stamp := fmt.Sprintf("%d:%d:%d:%d:%d:%d", meta.Ino, meta.Size, meta.Mtimespec.Sec,
		meta.Mtimespec.Nsec, meta.Birthtimespec.Sec, meta.Birthtimespec.Nsec)
	object := strings.Repeat("d", 64)
	hash := sha256.Sum256(x.data)
	digest := hex.EncodeToString(hash[:])
	path := filepath.Join(x.primary, object)
	must(t, os.WriteFile(path, x.data, 0600))
	for _, bad := range []string{"", "a:b:c:d:e:f", stamp + ":0", "1:4:4:1000000000:0:0"} {
		if x.a.cat.restore(x.v.relative, bad, object, digest, 0, len(x.data)) {
			t.Fatal("invalid generation", bad)
		}
	}
	if x.a.cat.restore(x.v.relative, stamp, object, "short", 0, len(x.data)) ||
		x.a.cat.restore(x.v.relative, stamp, "../outside", digest, 0, len(x.data)) ||
		!x.a.cat.restore(x.v.relative, stamp, object, digest, 0, len(x.data)) {
		t.Fatal("restore acceptance")
	}
	k := key{x.v.token(), piece}
	got, h := x.a.cat.read(k, piece)
	if !bytes.Equal(got, x.data[piece:2*piece]) || !x.b.cat.verify(k, got, h) {
		t.Fatal("partial range from a complete block")
	}
	got, h = x.a.cat.read(key{k.file, 0}, len(x.data))
	if !bytes.Equal(got, x.data) || !x.a.cat.verify(key{k.file, 0}, got, h) {
		t.Fatal("full block verification")
	}
	got[0] ^= 1
	must(t, os.WriteFile(path, got, 0600))
	if got, _ = x.a.cat.read(k, piece); got != nil {
		t.Fatal("corruption outside the requested piece was ignored")
	}
}

func TestDeviceRecord(t *testing.T) {
	root := t.TempDir()
	t.Setenv("HOME", root)
	a, err := secret()
	must(t, err)
	b, err := secret()
	must(t, err)
	if len(a) != 32 || !bytes.Equal(a, b) {
		t.Fatal("device ID changed")
	}
	dir := filepath.Join(root, "Library", "Application Support", "vsFS", "Pairing")
	list, err := os.ReadDir(dir)
	must(t, err)
	if len(list) != 1 || list[0].Name() != "device.v1" {
		t.Fatal("incomplete record left behind")
	}
	file := filepath.Join(dir, "device.v1")
	must(t, os.Chmod(file, 0644))
	if _, err = secret(); err == nil {
		t.Fatal("accepted readable private material")
	}
	must(t, os.Chmod(file, 0600))
	must(t, os.Rename(file, file+".keep"))
	must(t, os.Symlink(file+".keep", file))
	if _, err = secret(); err == nil {
		t.Fatal("accepted symlinked device record")
	}
}
