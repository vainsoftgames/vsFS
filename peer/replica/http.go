package replica

import (
	"context"
	"crypto/tls"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"strconv"
	"strings"
	"time"
)

const prefix = "/vsfs-ha/v1/"
const catalogPath = prefix + "index"
const objectPath = prefix + "chunks/"

// Select the catalog and load the allowed object in the same read section.
// Catalog heartbeats never wait for disk I/O.
func (s *Store) readObject(hash string) ([]byte, int) {
	s.readers.RLock()
	defer s.readers.RUnlock()
	v := s.current.Load()
	if v == nil || v.state.Updated == 0 {
		return nil, http.StatusServiceUnavailable
	}
	n, ok := v.allowed[hash]
	if !ok || n <= 0 {
		return nil, http.StatusNotFound
	}
	b, err := s.blob(hash, n)
	if err != nil {
		s.damaged.Store(hash, true)
		return nil, http.StatusServiceUnavailable
	}
	return b, http.StatusOK
}

// The TLS listener can access one complete local generation. Requests never
// carry filenames, select new material or invoke any SMB operation.
func (s *Store) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet || r.URL.RawQuery != "" || r.URL.RawPath != "" || r.URL.IsAbs() || r.ContentLength != 0 {
		http.NotFound(w, r)
		return
	}
	v := s.current.Load()
	if v == nil || v.state.Updated == 0 {
		http.Error(w, "unavailable", http.StatusServiceUnavailable)
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	if r.URL.Path == catalogPath {
		tag := "\"" + v.etag + "\""
		w.Header().Set("ETag", tag)
		if r.Header.Get("If-None-Match") == tag {
			w.WriteHeader(http.StatusNotModified)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Content-Length", strconv.Itoa(len(v.manifest)))
		_, _ = w.Write(v.manifest)
		return
	}
	hash, ok := strings.CutPrefix(r.URL.Path, objectPath)
	if !ok || !isHash(hash) {
		http.NotFound(w, r)
		return
	}
	b, status := s.readObject(hash)
	if status != http.StatusOK {
		http.Error(w, "unavailable", status)
		return
	}
	w.Header().Set("Content-Type", "application/octet-stream")
	w.Header().Set("Content-Length", strconv.Itoa(len(b)))
	_, _ = w.Write(b)
}

func (s *Store) Serve(ctx context.Context, ln net.Listener) error {
	cfg, err := trust(s.cert, s.config.Clients, true)
	if err != nil {
		return err
	}
	addr, ok := ln.Addr().(*net.TCPAddr)
	if !ok || Address(addr.String(), s.config.Fixture) != nil || (!s.config.Fixture && addr.String() != s.config.Listen) {
		return errors.New("unexpected replica listener")
	}
	slots := make(chan struct{}, maxReplicaRequests)
	server := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case slots <- struct{}{}:
			defer func() { <-slots }()
			s.ServeHTTP(w, r)
		default:
			http.Error(w, "busy", http.StatusServiceUnavailable)
		}
	}),
		// net/http also uses the shortest of the header/read/write
		// timeouts for both directions of the TLS handshake.
		ReadHeaderTimeout: 2 * time.Second,
		ReadTimeout:       5 * time.Second,
		WriteTimeout:      10 * time.Second,
		IdleTimeout:       heartbeat + 10*time.Second,
		MaxHeaderBytes:    8192,
		ErrorLog:          log.New(io.Discard, "", 0),
	}

	// Serve returns as soon as shutdown closes the listener. Join the
	// drain before the caller releases the replica's exclusive store lock.
	drained := make(chan struct{})
	stop := context.AfterFunc(ctx, func() {
		defer close(drained)
		grace, cancel := context.WithTimeout(context.Background(), server.WriteTimeout)
		defer cancel()
		if server.Shutdown(grace) != nil {
			_ = server.Close()
		}
	})
	err = server.Serve(tls.NewListener(newAdmissionListener(ln), cfg))
	if !stop() {
		<-drained
	} else {
		// A listener error also needs to close any established sessions.
		_ = server.Close()
	}
	if ctx.Err() != nil && errors.Is(err, http.ErrServerClosed) {
		return nil
	}
	return err
}
