//go:build windows && vsfs_initiator && !vsfs_fixture

package main

// Preserve the six-function ABI and the production per-user identity.
// The fixture switch always stays local, even in this distribution.
func pairingSecret(hot, cold string) ([]byte, error) { return secret() }
func startSession(p *node, fixture bool) error {
	if fixture {
		return p.start(true)
	}
	return p.startInitiator()
}
