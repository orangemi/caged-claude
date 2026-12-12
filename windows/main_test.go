package main

import (
	"reflect"
	"testing"
)

func TestWSLPath(t *testing.T) {
	for in, want := range map[string]string{
		`C:\Users\me\AppData\Local\Temp`: "/mnt/c/Users/me/AppData/Local/Temp",
		`D:\`:                            "/mnt/d",
		`\\wsl.localhost\Ubuntu\home\me\Projects\a`: "/home/me/Projects/a",
		`\\wsl$\Ubuntu\home\me\Projects\`:           "/home/me/Projects",
		`\\WSL.LOCALHOST\Ubuntu`:                    "/",
		`\\?\UNC\wsl.localhost\Ubuntu\home\me`:      "/home/me",
	} {
		if got := wslPath(in); got != want {
			t.Errorf("wslPath(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestArgumentsAreAppendedUntouched(t *testing.T) {
	cfg := config{Command: []string{"wsl.exe", "--cd", "{wslcwd}", "-e", "/p/bin/claude", "{cwd}"}}
	args := []string{"--print", "--append-system-prompt", "a \"quoted\"\nprompt {cwd}"}
	got := expand(cfg, `C:\Users\me`, args)
	want := []string{"wsl.exe", "--cd", "/mnt/c/Users/me", "-e", "/p/bin/claude", `C:\Users\me`,
		"--print", "--append-system-prompt", "a \"quoted\"\nprompt {cwd}"}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("expand = %q, want %q", got, want)
	}
}
