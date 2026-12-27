// Package main supplies the optional per-volume peer cache shared library.
// Discovery only locates endpoints. Neither the name nor an IP grants access.
package main

import (
	"crypto/ed25519"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"errors"
	"io"
	"math/big"
	"os"
	"path/filepath"
	"runtime"
	"sync"
	"time"
)

const alpn = "vsfs-cache/1"
const reverseALPN = "vsfs-cache-reverse/1"
const certName = "vsfs-peer.local"

var identityLock sync.Mutex

type identity struct {
	id   string
	cert tls.Certificate
}

// Keep the master out of profiles, HOT and the network share. The public ID
// changes when either path changes, so a different library must be paired.
func secret() ([]byte, error) {
	identityLock.Lock()
	defer identityLock.Unlock()
	home, err := os.UserConfigDir()
	if runtime.GOOS == "windows" {
		home, err = os.Getenv("LOCALAPPDATA"), nil
	}
	if err != nil || !filepath.IsAbs(home) {
		return nil, errors.New("no local user directory")
	}
	dir := filepath.Join(home, "vsFS", "Pairing")
	if err = os.MkdirAll(dir, 0700); err != nil {
		return nil, err
	}
	s, err := os.Lstat(dir)
	if err != nil || !s.IsDir() || (runtime.GOOS != "windows" && s.Mode().Perm()&0077 != 0) {
		return nil, errors.New("pairing directory is not private")
	}
	path := filepath.Join(dir, "device.v1")
	// Seal before creating the device record. In particular, a locked
	// Windows profile must not leave an empty key file that blocks retry.
	// Publish a complete, fsynced record without replacing a concurrent win.
	s, err = os.Lstat(path)
	if os.IsNotExist(err) {
		key := make([]byte, 32)
		rand.Read(key)
		p, err := seal(key)
		if err != nil {
			clear(key)
			return nil, err
		}
		file, err := os.CreateTemp(dir, ".pair-*")
		if err != nil {
			clear(key)
			return nil, err
		}
		defer os.Remove(file.Name())
		_, err = file.Write(p)
		if err == nil {
			err = file.Sync()
		}
		if closed := file.Close(); err == nil {
			err = closed
		}
		if err != nil {
			clear(key)
			return nil, err
		}
		if err = os.Link(file.Name(), path); err == nil {
			return key, nil
		}
		clear(key)
		if !os.IsExist(err) {
			return nil, err
		}
	}
	s, err = os.Lstat(path)
	if err != nil || !s.Mode().IsRegular() || s.Size() > 4096 ||
		(runtime.GOOS != "windows" && s.Mode().Perm()&0077 != 0) {
		return nil, errors.New("invalid pairing record")
	}
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	actual, err := f.Stat()
	if err != nil || !os.SameFile(s, actual) {
		return nil, errors.New("pairing record changed")
	}
	b, err := io.ReadAll(io.LimitReader(f, 4097))
	if err != nil {
		return nil, err
	}
	key, err := unseal(b)
	if err != nil || len(key) != 32 {
		return nil, errors.New("invalid pairing key")
	}
	return key, nil
}

func makeIdentity(hot, cold string) (identity, error) {
	if !filepath.IsAbs(hot) || !filepath.IsAbs(cold) {
		return identity{}, errors.New("absolute roots required")
	}
	k, err := pairingSecret(hot, cold)
	if err != nil {
		return identity{}, err
	}
	defer clear(k)
	h := hmac.New(sha256.New, k)
	io.WriteString(h, "vsFS / peer identity / v1\x00")
	io.WriteString(h, filepath.Clean(hot))
	io.WriteString(h, "\x00")
	io.WriteString(h, filepath.Clean(cold))
	return newIdentity(ed25519.NewKeyFromSeed(h.Sum(nil)))
}
func newIdentity(key ed25519.PrivateKey) (identity, error) {
	pub := key.Public().(ed25519.PublicKey)
	serial, err := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 128))
	if err != nil {
		return identity{}, err
	}
	now := time.Now()
	t := &x509.Certificate{SerialNumber: serial.Add(serial, big.NewInt(1)), Subject: pkix.Name{CommonName: certName},
		DNSNames: []string{certName}, NotBefore: now.Add(-24 * time.Hour), NotAfter: now.AddDate(1, 0, 0),
		KeyUsage:    x509.KeyUsageDigitalSignature,
		ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth, x509.ExtKeyUsageServerAuth}}
	der, err := x509.CreateCertificate(rand.Reader, t, t, pub, key)
	if err != nil {
		return identity{}, err
	}
	leaf, err := x509.ParseCertificate(der)
	if err != nil {
		return identity{}, err
	}
	return identity{id: hex.EncodeToString(pub), cert: tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key, Leaf: leaf}}, nil
}

func (self identity) config(remote string, server bool) (*tls.Config, error) {
	pin, err := hex.DecodeString(remote)
	if err != nil || len(pin) != ed25519.PublicKeySize || hex.EncodeToString(pin) == self.id {
		return nil, errors.New("invalid paired ID")
	}
	cfg := &tls.Config{
		Certificates: []tls.Certificate{self.cert}, MinVersion: tls.VersionTLS13,
		NextProtos: []string{alpn}, SessionTicketsDisabled: true,
	}
	usage := x509.ExtKeyUsageServerAuth
	if server {
		cfg.NextProtos = []string{alpn, reverseALPN}
		cfg.ClientAuth = tls.RequireAnyClientCert
		usage = x509.ExtKeyUsageClientAuth
	} else {
		// DNS-SD addresses are untrusted. Use the exact out-of-band key
		// and the verified self-signed leaf below instead of public CAs.
		cfg.InsecureSkipVerify = true
		cfg.ServerName = certName
	}
	cfg.VerifyConnection = func(s tls.ConnectionState) error {
		if (s.NegotiatedProtocol != alpn && s.NegotiatedProtocol != reverseALPN) || len(s.PeerCertificates) != 1 {
			return errors.New("unexpected peer")
		}
		leaf := s.PeerCertificates[0]
		pub, ok := leaf.PublicKey.(ed25519.PublicKey)
		if !ok || !hmac.Equal(pub, pin) {
			return errors.New("unpaired key")
		}
		if err := leaf.CheckSignature(leaf.SignatureAlgorithm, leaf.RawTBSCertificate, leaf.Signature); err != nil {
			return err
		}
		roots := x509.NewCertPool()
		roots.AddCert(leaf)
		_, err := leaf.Verify(x509.VerifyOptions{Roots: roots, DNSName: certName, KeyUsages: []x509.ExtKeyUsage{usage}})
		return err
	}
	return cfg, nil
}
