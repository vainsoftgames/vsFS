package main

/*
#include <dns_sd.h>
#include <stdlib.h>
#include <poll.h>
#include <arpa/inet.h>
#include <string.h>

typedef struct {
    int ok;
    uint16_t port;
    char host[kDNSServiceMaxDomainName];
    unsigned char ip[4];
} vsEndpoint;

static DNSServiceRef publishVS(uint32_t idx,const char *name,uint16_t port) {
    DNSServiceRef registration = NULL;
    unsigned char txt[]={3,'v','=','1'};
    DNSServiceErrorType e=DNSServiceRegister(&registration,0,idx,name,"_vsfs-cache._tcp","local.",NULL,
                    htons(port),sizeof(txt),txt,NULL,NULL);
    return e ? NULL : registration;
}
static void resolvedVS(DNSServiceRef ref,DNSServiceFlags flags,uint32_t index,DNSServiceErrorType error,
                      const char *name,const char *host,uint16_t port,uint16_t len,const unsigned char *txt,void *arg) {
    if(error||!host||strlen(host)>=kDNSServiceMaxDomainName||len!=4||memcmp(txt,"\003v=1",4))return;
    vsEndpoint *ep=arg;
    strlcpy(ep->host,host,sizeof(ep->host));
    ep->port=ntohs(port);
    ep->ok=1;
}
static void addressedVS(DNSServiceRef ref,DNSServiceFlags flags,uint32_t index,DNSServiceErrorType error,
                const char *host,const struct sockaddr *addr,uint32_t ttl,void *arg) {
    if(error||!(flags&kDNSServiceFlagsAdd)||!addr||addr->sa_family!=AF_INET)return;
    vsEndpoint *ep=arg;
    memcpy(ep->ip,&((const struct sockaddr_in *)addr)->sin_addr,4);
    ep->ok=1;
}
static int receiveVS(DNSServiceRef ref) {
    struct pollfd f={DNSServiceRefSockFD(ref),POLLIN,0};
    int ok=poll(&f,1,1250)>0 && (f.revents & POLLIN) && DNSServiceProcessResult(ref)==0;
    DNSServiceRefDeallocate(ref);
    return ok;
}
// Resolve only the known paired instance. No local hostname search list
// or unicast DNS is used. The local-only fixture never leaves the machine.
static vsEndpoint resolveVS(uint32_t idx,const char *name) {
    vsEndpoint ep={0};
    DNSServiceRef ref=NULL;
    if(DNSServiceResolve(&ref,0,idx,name,"_vsfs-cache._tcp","local.",resolvedVS,&ep))return ep;
    if(!receiveVS(ref)||!ep.ok){ep.ok=0;return ep;}
    if(idx==kDNSServiceInterfaceIndexLocalOnly){ ep.ip[0]=127;ep.ip[3]=1;return ep;}
    ep.ok=0;
    size_t n=strlen(ep.host);
    if(n<8||strcasecmp(ep.host+n-7,".local."))return ep;
    if(DNSServiceGetAddrInfo(&ref,0,idx,kDNSServiceProtocol_IPv4,ep.host,addressedVS,&ep))return ep;
    if(!receiveVS(ref))ep.ok=0;
    return ep;
}
*/
import "C"
import (
	"errors"
	"net"
	"time"
	"unsafe"
)

func interfaceIndex(iface net.Interface) C.uint32_t {
	if iface.Flags&net.FlagLoopback != 0 {
		return C.uint32_t(0xffffffff)
	}
	return C.uint32_t(iface.Index)
}

func (p *node) register(iface net.Interface, label string, port int) error {
	if iface.Flags&net.FlagLoopback == 0 {
		if err := p.registerLAN(iface, label, port); err == nil {
			return nil
		}
	}
	name := C.CString(label)
	defer C.free(unsafe.Pointer(name))
	registration := C.publishVS(interfaceIndex(iface), name, C.uint16_t(port))
	if registration == nil {
		return errors.New("Bonjour registration failed")
	}
	p.wg.Go(func() { <-p.ctx.Done(); C.DNSServiceRefDeallocate(registration) })
	return nil
}
func (p *node) browse(iface net.Interface, out chan<- *net.TCPAddr) {
	label := instance(p.remote)
	name := C.CString(label)
	defer C.free(unsafe.Pointer(name))
	for p.ctx.Err() == nil {
		ep := C.resolveVS(interfaceIndex(iface), name)
		next := 2 * time.Second
		if ep.ok != 0 {
			ip := net.IPv4(byte(ep.ip[0]), byte(ep.ip[1]), byte(ep.ip[2]), byte(ep.ip[3]))
			if addr := p.target(label, int(ep.port), []string{"v=1"}, []net.IP{ip}); addr != nil {
				select {
				case out <- addr:
				default:
				}
				if p.connected.Load() > 0 {
					next = 15 * time.Second
				}
			}
		}
		select {
		case <-p.ctx.Done():
			return
		case <-time.After(next):
		}
	}
}
