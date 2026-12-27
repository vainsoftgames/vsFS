package replica

import (
	"crypto/ed25519"
	"crypto/rand"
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
	"time"
)

const dnsName = "vsfs-ha.local"

// Each CLI provider and client has an independent private record. Never
// put the private key in the shared profile, the selection or the cache.
func Key(path string, create bool) (tls.Certificate, error) {
	var empty tls.Certificate
	if !absolute(path) {
		return empty, errors.New("use an absolute path for the private key")
	}
	if err := localPrivate(filepath.Dir(path)); err != nil {
		return empty, err
	}
	if create {
		_, secret, err := ed25519.GenerateKey(rand.Reader)
		if err != nil {
			return empty, err
		}
		defer clear(secret)
		data, err := seal(secret.Seed())
		if err != nil {
			return empty, err
		}
		defer clear(data)
		f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			return empty, err
		}
		_, err = f.Write(data)
		if err == nil {
			err = f.Sync()
		}
		if e := f.Close(); err == nil {
			err = e
		}
		if err != nil {
			return empty, err
		}
	}
	s, err := os.Lstat(path)
	if err != nil || !s.Mode().IsRegular() || s.Size() > 4096 || (runtime.GOOS != "windows" && s.Mode().Perm()&0077 != 0) {
		return empty, errors.New("private key unavailable or not private")
	}
	f, err := os.Open(path)
	if err != nil {
		return empty, err
	}
	defer f.Close()
	actual, err := f.Stat()
	if err != nil || !os.SameFile(s, actual) {
		return empty, errors.New("key changed")
	}
	data, err := io.ReadAll(io.LimitReader(f, 4097))
	defer clear(data)
	if err != nil {
		return empty, err
	}
	seed, err := unseal(data)
	defer clear(seed)
	if err != nil || len(seed) != ed25519.SeedSize {
		return empty, errors.New("invalid private key")
	}
	return Certificate(ed25519.NewKeyFromSeed(seed))
}
func Certificate(key ed25519.PrivateKey) (tls.Certificate, error) {
	var empty tls.Certificate
	n, err := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 128))
	if err != nil {
		return empty, err
	}
	now := time.Now()
	t := x509.Certificate{SerialNumber: n.Add(n, big.NewInt(1)), Subject: pkix.Name{CommonName: dnsName}, DNSNames: []string{dnsName}, NotBefore: now.Add(-24 * time.Hour), NotAfter: now.AddDate(1, 0, 0), KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth, x509.ExtKeyUsageServerAuth}}
	der, err := x509.CreateCertificate(rand.Reader, &t, &t, key.Public(), key)
	if err != nil {
		return empty, err
	}
	leaf, err := x509.ParseCertificate(der)
	if err != nil {
		return empty, err
	}
	return tls.Certificate{PrivateKey: key, Leaf: leaf, Certificate: [][]byte{der}}, nil
}
func ID(cert tls.Certificate) string {
	if cert.Leaf != nil {
		if pub, ok := cert.Leaf.PublicKey.(ed25519.PublicKey); ok {
			return hex.EncodeToString(pub)
		}
	}
	return ""
}
func trust(cert tls.Certificate, pins []string, server bool) (*tls.Config, error) {
	allow := map[string]bool{}
	for _, pin := range pins {
		if !isHash(pin) || pin == ID(cert) || allow[pin] {
			return nil, errors.New("invalid peer ID")
		}
		allow[pin] = true
	}
	if len(allow) == 0 || ID(cert) == "" {
		return nil, errors.New("missing identity")
	}
	// Only the pinned, self-signed leaf is its own trust anchor. Neither
	// DNS, an IP address nor the system CA pool can authorize any device.
	usage := x509.ExtKeyUsageServerAuth
	c := &tls.Config{MinVersion: tls.VersionTLS13, NextProtos: []string{"http/1.1"}, SessionTicketsDisabled: true}
	// Support continuously running providers without rotating the trusted key.
	current := func() (*tls.Certificate, error) {
		if time.Until(cert.Leaf.NotAfter) > 7*24*time.Hour {
			return &cert, nil
		}
		renewed, err := Certificate(cert.PrivateKey.(ed25519.PrivateKey))
		return &renewed, err
	}
	if server {
		c.GetCertificate = func(*tls.ClientHelloInfo) (*tls.Certificate, error) { return current() }
		c.ClientAuth = tls.RequireAnyClientCert
		usage = x509.ExtKeyUsageClientAuth
	} else {
		c.GetClientCertificate = func(*tls.CertificateRequestInfo) (*tls.Certificate, error) { return current() }
		c.ServerName = dnsName
		c.InsecureSkipVerify = true // VerifyConnection verifies the pinned leaf, signature, purpose and validity.
	}
	c.VerifyConnection = func(s tls.ConnectionState) error {
		if s.NegotiatedProtocol != "http/1.1" || len(s.PeerCertificates) != 1 {
			return errors.New("unexpected TLS protocol or chain")
		}
		leaf := s.PeerCertificates[0]
		pub, ok := leaf.PublicKey.(ed25519.PublicKey)
		if !ok || !allow[hex.EncodeToString(pub)] {
			return errors.New("unpaired machine")
		}
		if err := leaf.CheckSignature(leaf.SignatureAlgorithm, leaf.RawTBSCertificate, leaf.Signature); err != nil {
			return err
		}
		roots := x509.NewCertPool()
		roots.AddCert(leaf)
		_, err := leaf.Verify(x509.VerifyOptions{Roots: roots, DNSName: dnsName, KeyUsages: []x509.ExtKeyUsage{usage}})
		return err
	}
	return c, nil
}
