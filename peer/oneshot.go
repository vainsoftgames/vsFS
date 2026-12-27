// Some multicast responders answer an explicit question from a high UDP
// port but never appear in the system-wide responder cache. Use a bounded
// one-shot mDNS query for just our pinned service (RFC 6762 §§5.1, 5.4).
// This supplies a candidate, never authority. The TLS pin still decides.
package main

import (
	"context"
	"crypto/rand"
	"encoding/binary"
	"net"
	"strings"
	"time"

	"golang.org/x/net/dns/dnsmessage"
	"golang.org/x/net/ipv4"
)

const serviceSuffix = "." + service + ".local."

func serviceQuestion(id uint16, label string) ([]byte, error) {
	host, err := dnsmessage.NewName(label + serviceSuffix)
	if err != nil {
		return nil, err
	}
	msg := dnsmessage.Message{Header: dnsmessage.Header{ID: id}, Questions: []dnsmessage.Question{
		{Name: host, Type: dnsmessage.TypeSRV, Class: dnsmessage.ClassINET | 0x8000},
	}}
	return msg.Pack()
}

// Accept complete, non-expired SRV/TXT/A data from one on-link origin.
// There is no system resolver lookup, endpoint redirection or address scan.
func (p *node) serviceAnswer(data []byte, from *net.UDPAddr, id uint16) *net.TCPAddr {
	if from == nil || from.Port != 5353 || from.IP.To4() == nil || !from.IP.IsPrivate() ||
		!p.addr.Contains(from.IP) || from.IP.Equal(p.addr.IP) || len(data) < 12 || len(data) > 4096 {
		return nil
	}
	if binary.BigEndian.Uint16(data) != id || binary.BigEndian.Uint16(data[4:]) > 1 {
		return nil
	}
	for i := 6; i < 12; i += 2 {
		if binary.BigEndian.Uint16(data[i:]) > 48 {
			return nil
		}
	}
	var m dnsmessage.Message
	if m.Unpack(data) != nil || !m.Response || !m.Authoritative || m.Truncated || m.OpCode != 0 || m.RCode != dnsmessage.RCodeSuccess {
		return nil
	}
	label := instance(p.remote)
	name := label + serviceSuffix
	for _, q := range m.Questions {
		if !strings.EqualFold(q.Name.String(), name) || q.Type != dnsmessage.TypeSRV || q.Class&0x7fff != dnsmessage.ClassINET {
			return nil
		}
	}
	var srv *dnsmessage.SRVResource
	var txt *dnsmessage.TXTResource
	records := append(m.Answers, m.Additionals...)
	for _, r := range records {
		if !strings.EqualFold(r.Header.Name.String(), name) || r.Header.Class&0x7fff != dnsmessage.ClassINET || r.Header.TTL == 0 {
			continue
		}
		switch v := r.Body.(type) {
		case *dnsmessage.SRVResource:
			if srv != nil {
				return nil
			}
			srv = v
		case *dnsmessage.TXTResource:
			if txt != nil {
				return nil
			}
			txt = v
		}
	}
	if srv == nil || txt == nil {
		return nil
	}
	dest := srv.Target.String()
	if !strings.HasSuffix(strings.ToLower(dest), ".local.") || len(dest) <= 7 {
		return nil
	}
	for _, r := range records {
		if aa, ok := r.Body.(*dnsmessage.AResource); ok && r.Header.TTL > 0 && r.Header.Class&0x7fff == dnsmessage.ClassINET && strings.EqualFold(dest, r.Header.Name.String()) && from.IP.Equal(net.IP(aa.A[:])) {
			return p.target(label, int(srv.Port), txt.TXT, []net.IP{from.IP})
		}
	}
	return nil
}

func (p *node) queryService(nic net.Interface) *net.TCPAddr {
	s, e := net.ListenUDP("udp4", &net.UDPAddr{IP: p.addr.IP})
	if e != nil {
		return nil
	}
	defer s.Close()
	stop := context.AfterFunc(p.ctx, func() { s.Close() })
	defer stop()
	pkt := ipv4.NewPacketConn(s)
	if pkt.SetMulticastInterface(&nic) != nil || pkt.SetMulticastTTL(255) != nil {
		return nil
	}
	var b [2]byte
	rand.Read(b[:])
	id := binary.BigEndian.Uint16(b[:])
	if id == 0 {
		id = 1
	}
	q, e := serviceQuestion(id, instance(p.remote))
	if e != nil {
		return nil
	}
	if s.SetDeadline(time.Now().Add(900*time.Millisecond)) != nil {
		return nil
	}
	if _, e = s.WriteToUDP(q, &net.UDPAddr{IP: net.IPv4(224, 0, 0, 251), Port: 5353}); e != nil {
		return nil
	}
	var buffer [4097]byte
	for i := 0; i < 16; i++ {
		n, src, e := s.ReadFromUDP(buffer[:])
		if e != nil {
			return nil
		}
		if a := p.serviceAnswer(buffer[:n], src, id); a != nil {
			return a
		}
	}
	return nil
}

func (p *node) refreshService(nic net.Interface, out chan<- *net.TCPAddr) {
	interval := 400 * time.Millisecond
	timer := time.NewTimer(interval)
	defer timer.Stop()
	for {
		select {
		case <-p.ctx.Done():
			return
		case <-timer.C:
		}
		if p.connected.Load() == 0 {
			if a := p.queryService(nic); a != nil {
				select {
				case out <- a:
				default:
				}
			}
			interval = min(18*time.Second, max(2*time.Second, interval*2))
		} else {
			interval = 2 * time.Second
		}
		timer.Reset(interval)
	}
}
