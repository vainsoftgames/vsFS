//go:build !vsfs_fixture

package main

func pairingSecret(hot, cold string) ([]byte, error) { return secret() }
func startSession(p *node, fixture bool) error       { return p.start(fixture) }
