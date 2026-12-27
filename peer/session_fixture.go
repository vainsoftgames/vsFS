//go:build vsfs_fixture

// Separate, test-only build for a non-interactive CI worker. No persistent
// identity, no external interface, and no way to start a production session.
package main

import (
	"crypto/rand"
	"errors"
	"net"
	"os"
	"path/filepath"
	"sync"
)

var ephemeral = sync.OnceValue(func() [32]byte {
	var k [32]byte
	rand.Read(k[:])
	return k
})
var localSessions sync.Map

func pairingSecret(hot, cold string) ([]byte, error) {
	root := os.Getenv("VSFS_TEST_DIR")
	within := func(path string) bool {
		rel, err := filepath.Rel(root, path)
		return err == nil && filepath.IsLocal(rel) && rel != "."
	}
	if !filepath.IsAbs(root) || !within(hot) || !within(cold) {
		return nil, errors.New("requires isolated test roots")
	}
	k := ephemeral()
	return k[:], nil
}

func startSession(p *node, fixture bool) error {
	if !fixture {
		return errors.New("test binary requires loopback")
	}
	// Multicast on loopback is not portable. For a transport-only test,
	// publish socket endpoints inside this process, retaining real TLS,
	// normal pin verification, and the full on-disk generation checks.
	if os.Getenv("VSFS_TEST_MDNS") == "1" {
		return p.start(true)
	}
	if err := p.listen(&net.IPNet{IP: net.IPv4(127, 0, 0, 1), Mask: net.CIDRMask(32, 32)}); err != nil {
		return err
	}
	localSessions.Store(p.local, p)
	p.wg.Go(func() { <-p.ctx.Done(); localSessions.CompareAndDelete(p.local, p) })
	if target, ok := localSessions.Load(p.remote); ok {
		o := target.(*node)
		if o.remote != p.local {
			return errors.New("unpaired")
		}
		if err := p.connect(o.ln.Addr().(*net.TCPAddr)); err != nil {
			return err
		}
		return o.connect(p.ln.Addr().(*net.TCPAddr))
	}
	return nil
}
