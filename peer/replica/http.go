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
	if !ok || !isHash(hash) || v.allowed[hash] == 0 {
		http.NotFound(w, r)
		return
	}
	b, err := s.blob(hash, v.allowed[hash])
	if err != nil {
		s.damaged.Store(hash, true)
		http.Error(w, "unavailable", http.StatusServiceUnavailable)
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
	slots := make(chan struct{}, 12)
	server := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case slots <- struct{}{}:
			defer func() { <-slots }()
			s.ServeHTTP(w, r)
		default:
			http.Error(w, "busy", http.StatusServiceUnavailable)
		}
	}), ReadHeaderTimeout: 3 * time.Second, ReadTimeout: 5 * time.Second, WriteTimeout: 10 * time.Second, IdleTimeout: 45 * time.Second, MaxHeaderBytes: 8192, ErrorLog: log.New(io.Discard, "", 0)}
	cancel := context.AfterFunc(ctx, func() { _ = server.Close() })
	defer cancel()
	err = server.Serve(tls.NewListener(ln, cfg))
	if ctx.Err() != nil && errors.Is(err, http.ErrServerClosed) {
		return nil
	}
	return err
}
