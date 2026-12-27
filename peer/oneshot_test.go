package main

import (
	"net"
	"strings"
	"testing"

	"golang.org/x/net/dns/dnsmessage"
)

func TestSingleInstanceDNS(t *testing.T) {
	const id = uint16(0x6b4f)
	p := node{remote: strings.Repeat("d", 64), addr: &net.IPNet{IP: net.IPv4(192, 168, 20, 2), Mask: net.CIDRMask(24, 32)}}
	label := instance(p.remote)
	from := &net.UDPAddr{IP: net.IPv4(192, 168, 20, 3), Port: 5353}
	host := dnsmessage.MustNewName(label + ".local.")
	name := dnsmessage.MustNewName(label + serviceSuffix)
	question, e := serviceQuestion(id, label)
	must(t, e)
	var msg dnsmessage.Message
	must(t, msg.Unpack(question))
	if msg.ID != id || msg.Response || len(msg.Questions) != 1 || msg.Questions[0].Type != dnsmessage.TypeSRV ||
		msg.Questions[0].Name.String() != name.String() || msg.Questions[0].Class != 0x8001 {
		t.Fatal("not a targeted QU query")
	}
	build := func() dnsmessage.Message {
		hh := dnsmessage.ResourceHeader{Name: name, Class: 0x8001, TTL: 45}
		return dnsmessage.Message{
			Header: dnsmessage.Header{ID: id, Response: true, Authoritative: true},
			Answers: []dnsmessage.Resource{
				{Header: hh, Body: &dnsmessage.SRVResource{Port: 33443, Target: host}},
				{Header: hh, Body: &dnsmessage.TXTResource{TXT: []string{"v=1"}}},
			},
			Additionals: []dnsmessage.Resource{{
				Header: dnsmessage.ResourceHeader{Name: host, Class: dnsmessage.ClassINET, TTL: 120},
				Body:   &dnsmessage.AResource{A: [4]byte{192, 168, 20, 3}},
			}},
		}
	}
	packet := func(m dnsmessage.Message) []byte { b, e := m.Pack(); must(t, e); return b }
	valid := packet(build())
	if a := p.serviceAnswer(valid, from, id); a == nil || !a.IP.Equal(from.IP) || a.Port != 33443 {
		t.Fatal("valid answer refused")
	}
	for name, change := range map[string]func(*dnsmessage.Message){
		"wrong question": func(m *dnsmessage.Message) {
			m.Questions = []dnsmessage.Question{{Name: host, Type: dnsmessage.TypeA, Class: 1}}
		},
		"truncated":       func(m *dnsmessage.Message) { m.Truncated = true },
		"query":           func(m *dnsmessage.Message) { m.Response = false },
		"unrelated label": func(m *dnsmessage.Message) { m.Answers[0].Header.Name = host },
		"version":         func(m *dnsmessage.Message) { m.Answers[1].Body.(*dnsmessage.TXTResource).TXT = []string{"v=2"} },
		"port":            func(m *dnsmessage.Message) { m.Answers[0].Body.(*dnsmessage.SRVResource).Port = 445 },
		"duplicate SRV":   func(m *dnsmessage.Message) { m.Answers = append(m.Answers, m.Answers[0]) },
		"duplicate TXT":   func(m *dnsmessage.Message) { m.Answers = append(m.Answers, m.Answers[1]) },
		"DNS delegation": func(m *dnsmessage.Message) {
			n := dnsmessage.MustNewName("test.invalid.")
			m.Answers[0].Body.(*dnsmessage.SRVResource).Target = n
			m.Additionals[0].Header.Name = n
		},
		"goodbye":          func(m *dnsmessage.Message) { m.Answers[0].Header.TTL = 0 },
		"no address":       func(m *dnsmessage.Message) { m.Additionals = nil },
		"address mismatch": func(m *dnsmessage.Message) { m.Additionals[0].Body.(*dnsmessage.AResource).A[3]++ },
	} {
		m := build()
		change(&m)
		if p.serviceAnswer(packet(m), from, id) != nil {
			t.Error("accepted", name)
		}
	}
	for i := range valid {
		if p.serviceAnswer(valid[:i], from, id) != nil {
			t.Fatal("accepted incomplete packet", i)
		}
	}
	if p.serviceAnswer(valid, from, id+1) != nil || p.serviceAnswer(valid, &net.UDPAddr{IP: from.IP, Port: 53}, id) != nil {
		t.Fatal("wrong transaction or source port")
	}
	p.addr.IP = net.IPv4(192, 168, 40, 2)
	if p.serviceAnswer(valid, from, id) != nil {
		t.Fatal("non-local peer")
	}
}
