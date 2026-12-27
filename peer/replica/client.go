package replica

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type endpoint struct {
	url    string
	client *http.Client
	// The index and etag are only read under refresh. File hashes are immutable.
	index   []Entry
	etag    string
	pause   atomic.Int64
	fixture bool
	health  atomic.Pointer[observation]
}
type Entry struct {
	File   File
	Token  string
	Copies int
}
type location struct {
	entry   Entry
	sources []*endpoint
}
type view struct {
	byToken    map[string]location
	trusted    []Entry
	active     []*endpoint
	validators [MaxReplicas]string // authenticated catalog digest per eligible server, in configured order
}
type Stats struct {
	Configured int
	Online     int
	Agreed     int
	Received   uint64
	Failovers  uint64
	Errors     uint64
	Nodes      []Health
}
type flight struct {
	ready chan struct{}
	data  []byte
	err   error
}
type Client struct {
	ctx                           context.Context
	cancel                        context.CancelFunc
	endpoints                     []*endpoint
	current                       atomic.Pointer[view]
	refresh                       sync.Mutex
	start                         sync.Once
	mu                            sync.Mutex
	chunks                        map[string]*flight
	order                         []string
	received, failovers, failures atomic.Uint64
}

func NewClient(cert tls.Certificate, lines []string, fixture bool) (*Client, error) {
	targets, err := Targets(lines, fixture)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithCancel(context.Background())
	c := &Client{ctx: ctx, cancel: cancel, chunks: map[string]*flight{}}
	c.current.Store(&view{})
	for _, server := range targets {
		trust, err := trust(cert, []string{server.ID}, false)
		if err != nil {
			cancel()
			return nil, err
		}
		t := &http.Transport{TLSClientConfig: trust, DialContext: (&net.Dialer{Timeout: 450 * time.Millisecond, KeepAlive: 30 * time.Second}).DialContext,
			MaxIdleConnsPerHost: 6, MaxConnsPerHost: 8, IdleConnTimeout: 30 * time.Second, TLSHandshakeTimeout: time.Second,
			ResponseHeaderTimeout: 1300 * time.Millisecond, DisableCompression: true, MaxResponseHeaderBytes: 8192}
		c.endpoints = append(c.endpoints, &endpoint{fixture: fixture, url: "https://" + server.Address, client: &http.Client{Transport: t, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}})
	}
	return c, nil
}
func (c *Client) Close() {
	c.cancel()
	for _, e := range c.endpoints {
		e.client.CloseIdleConnections()
	}
}
func (e *endpoint) get(ctx context.Context, route string, limit int, etag string, streaming chan<- struct{}) ([]byte, bool, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, e.url+route, nil)
	if err != nil {
		return nil, false, err
	}
	if etag != "" {
		req.Header.Set("If-None-Match", etag)
	}
	res, err := e.client.Do(req)
	if err != nil {
		return nil, false, fmt.Errorf("%w: %w", errTransport, err)
	}
	defer res.Body.Close()
	if res.StatusCode == 304 && etag != "" && res.Header.Get("ETag") == etag {
		return nil, true, nil
	}
	if res.StatusCode != 200 || res.ContentLength < 0 || res.ContentLength > int64(limit) {
		return nil, false, errors.New("replica unavailable")
	}
	// The length is required and bounded above. Allocate the payload once,
	// avoiding successive full copies for every concurrent 4 MiB transfer.
	if streaming != nil {
		if res.ContentLength != int64(limit) {
			return nil, false, errors.New("incorrect object length")
		}
		select {
		case streaming <- struct{}{}:
		default:
		}
	}
	b := make([]byte, int(res.ContentLength))
	if _, err = io.ReadFull(res.Body, b); err != nil {
		return nil, false, fmt.Errorf("%w: short replica reply: %w", errTransport, err)
	}
	return b, false, nil
}
func (e *endpoint) update(ctx context.Context) error {
	b, same, err := e.get(ctx, catalogPath, MaxManifest, e.etag, nil)
	if err != nil || same {
		return err
	}
	var catalog Manifest
	if err = Decode(b, &catalog); err != nil {
		return err
	}
	if err = Check(catalog); err != nil {
		return err
	}
	entries := make([]Entry, 0, len(catalog.Files))
	for _, f := range catalog.Files {
		entries = append(entries, Entry{File: f, Token: f.Token()})
	}
	e.index = entries
	e.etag = "\"" + digest(b) + "\""
	return nil
}

// Two distinct pinned keys must attest exactly the same path, time, size
// and complete sequence of hashes. A split vote never chooses a new version.
// Already authorized versions can still be read from a single surviving copy.
func (c *Client) Refresh() error { return c.refreshDue(true) }
func (c *Client) refreshDue(force bool) error {
	c.refresh.Lock()
	defer c.refresh.Unlock()
	if err := c.ctx.Err(); err != nil {
		return err
	}
	now := time.Now().UnixMilli()
	var due []*endpoint
	for _, e := range c.endpoints {
		if force || e.health.Load().due(now) {
			due = append(due, e)
		}
	}
	if len(due) == 0 {
		old := c.current.Load()
		valid := true
		for _, e := range old.active {
			if !e.health.Load().fresh(now) {
				valid = false
				break
			}
		}
		if valid {
			if len(old.active) == 0 {
				return errNoServers
			}
			return nil
		}
	}
	ctx, cancel := context.WithTimeout(c.ctx, 5*time.Second)
	defer cancel()
	var wait sync.WaitGroup
	for _, e := range due {
		wait.Go(func() { e.check(ctx) })
	}
	wait.Wait()
	now = time.Now().UnixMilli()
	// Conditional heartbeats on an unchanged set of servers are independent
	// of the number of files. Preserve the immutable, verified lookup tables.
	var validators [MaxReplicas]string
	for i, e := range c.endpoints {
		if e.health.Load().fresh(now) {
			validators[i] = e.etag
		}
	}
	if old := c.current.Load(); old.validators == validators {
		if len(old.active) == 0 {
			return errNoServers
		}
		return nil
	}
	v := &view{byToken: map[string]location{}, validators: validators}
	winners := map[string]Entry{}
	disputed := map[string]bool{}
	for i, e := range c.endpoints {
		if validators[i] == "" {
			continue
		}
		v.active = append(v.active, e)
		for _, entry := range e.index {
			item := v.byToken[entry.Token]
			item.sources = append(item.sources, e)
			item.entry = entry
			item.entry.Copies = len(item.sources)
			v.byToken[entry.Token] = item
		}
	}
	for _, loc := range v.byToken {
		a := loc.entry
		if a.Copies < 2 {
			continue
		}
		k := folded(a.File.Path)
		prev := winners[k]
		if a.Copies > prev.Copies {
			winners[k] = a
			disputed[k] = false
		} else if a.Copies == prev.Copies {
			disputed[k] = true
		}
	}
	for k, f := range winners {
		if !disputed[k] {
			v.trusted = append(v.trusted, f)
		}
	}
	slices.SortFunc(v.trusted, func(a, b Entry) int { return strings.Compare(a.File.Path, b.File.Path) })
	c.current.Store(v)
	if len(v.active) == 0 {
		return errNoServers
	}
	return nil
}
func (c *Client) fetch(hash string, n int, sources []*endpoint) ([]byte, error) {
	now := time.Now().UnixMilli()
	order := make([]*endpoint, 0, len(sources))
	for _, e := range sources {
		if e.health.Load().fresh(now) {
			order = append(order, e)
		}
	}
	if len(order) == 0 {
		return nil, errNoServers
	}
	slices.SortStableFunc(order, func(a, b *endpoint) int {
		if (a.pause.Load() > now) == (b.pause.Load() > now) {
			return 0
		}
		if a.pause.Load() > now {
			return 1
		}
		return -1
	})
	// Do not spend the full deadline on three stalled servers before the
	// fourth one gets a chance. Give a healthy first choice a head start.
	// A hard failure immediately advances to the next pinned copy.
	total, cancel := context.WithTimeout(c.ctx, 3400*time.Millisecond)
	defer cancel()
	type result struct {
		provider *endpoint
		data     []byte
	}
	replies := make(chan result, len(order))
	streaming := make(chan struct{}, 1)
	outstanding := map[*endpoint]bool{}
	next := 0
	start := func() {
		e := order[next]
		next++
		outstanding[e] = true
		go func() {
			ctx, stop := context.WithTimeout(total, 2400*time.Millisecond)
			defer stop()
			seen := e.health.Load()
			if !seen.fresh(time.Now().UnixMilli()) {
				replies <- result{provider: e}
				return
			}
			b, _, err := e.get(ctx, objectPath+hash, n, "", streaming)
			if errors.Is(err, errTransport) && total.Err() == nil {
				e.failed(seen, time.Now().UnixMilli())
			}
			if err != nil || len(b) != n || digest(b) != hash {
				b = nil
			}
			replies <- result{e, b}
		}()
	}
	const headStart = 200 * time.Millisecond
	timer := time.NewTimer(headStart)
	defer timer.Stop()
	for len(outstanding) > 0 || next < len(order) {
		if len(outstanding) == 0 {
			start()
			timer.Reset(headStart)
		}
		select {
		case <-total.Done():
			return nil, total.Err()
		case <-streaming:
			// Once a provider has sent a valid response header, allow a
			// slower link to finish before requesting redundant payloads.
			if next < len(order) {
				timer.Reset(700 * time.Millisecond)
			}
		case <-timer.C:
			if next < len(order) {
				start()
				timer.Reset(headStart)
			}
		case r := <-replies:
			delete(outstanding, r.provider)
			if r.data != nil {
				if r.provider != sources[0] {
					c.failovers.Add(1)
				}
				// Avoid repeating the penalty for each successive chunk.
				for slow := range outstanding {
					if slices.Index(order, slow) < slices.Index(order, r.provider) {
						slow.pause.Store(time.Now().Add(5 * time.Second).UnixMilli())
					}
				}
				c.received.Add(uint64(n))
				return r.data, nil
			}
			r.provider.pause.Store(time.Now().Add(5 * time.Second).UnixMilli())
			c.failures.Add(1)
			if next < len(order) {
				start()
				timer.Reset(headStart)
			}
		}
	}
	return nil, errors.New("no verified copy of this range is available")
}

// Avoid eight network transfers for the Mac's eight separate 512 KiB reads.
// Only verified chunks enter the bounded in-memory window.
func (c *Client) chunk(hash string, n int, sources []*endpoint) ([]byte, error) {
	c.mu.Lock()
	if f := c.chunks[hash]; f != nil {
		c.mu.Unlock()
		select {
		case <-c.ctx.Done():
			return nil, c.ctx.Err()
		case <-f.ready:
		}
		if f.err == nil && len(f.data) != n {
			return nil, errors.New("incorrect chunk length")
		}
		return f.data, f.err
	}
	if len(c.chunks) >= 12 {
		c.mu.Unlock()
		return nil, errors.New("too many replica requests")
	}
	f := &flight{ready: make(chan struct{})}
	c.chunks[hash] = f
	c.mu.Unlock()
	f.data, f.err = c.fetch(hash, n, sources)
	c.mu.Lock()
	if f.err != nil {
		delete(c.chunks, hash)
	} else {
		c.order = append(c.order, hash)
		if len(c.order) > 4 {
			delete(c.chunks, c.order[0])
			c.order = c.order[1:]
		}
	}
	close(f.ready)
	c.mu.Unlock()
	return f.data, f.err
}
func (c *Client) Read(token string, offset int64, into []byte) error {
	loc, ok := c.current.Load().byToken[token]
	f := loc.entry.File
	if !ok || !c.Has(token) || len(into) > Chunk || len(into) == 0 || offset < 0 || offset > f.Size-int64(len(into)) {
		return errors.New("file unavailable or invalid range")
	}
	if c.ctx.Err() != nil {
		return c.ctx.Err()
	}
	var first, second []byte
	i := int(offset / Chunk)
	part, err := c.chunk(f.Hashes[i], int(sizeAt(f, i)), loc.sources)
	if err != nil {
		return err
	}
	first = part[offset%Chunk:]
	if len(first) < len(into) {
		j := i + 1
		second, err = c.chunk(f.Hashes[j], int(sizeAt(f, j)), loc.sources)
		if err != nil {
			return fmt.Errorf("second range: %w", err)
		}
		if len(second) < len(into)-len(first) {
			return errors.New("missing second range")
		}
	}
	if c.ctx.Err() != nil {
		return c.ctx.Err()
	}
	n := copy(into, first)
	copy(into[n:], second)
	return nil
}
