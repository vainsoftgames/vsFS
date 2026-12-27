//go:build !windows

package main

// secret checks ownership scope and permissions before using this file.
func seal(p []byte) ([]byte, error)   { return p, nil }
func unseal(p []byte) ([]byte, error) { return p, nil }
