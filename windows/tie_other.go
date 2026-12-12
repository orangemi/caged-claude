//go:build !windows

package main

// tieChildren only matters on Windows; elsewhere the program is built for tests.
func tieChildren() {}
