// Command claude.exe lets a Windows client (xopc, Orca, ...) start the cage's
// Claude Code as if it were a Windows claude.
//
// Clients spawn the configured claude binary directly, with no shell, and talk
// to it over stdin/stdout (--input-format stream-json and so on). Windows cannot
// start a .cmd or .bat that way, and a client's binary setting takes no extra
// arguments, so this small program stands in: it reads claude.json next to
// itself, runs its "command" with the caller's arguments appended, passes
// stdin, stdout and stderr through untouched, and exits with the same code.
// `./cage install-windows-shim` builds it and writes claude.json, which runs
// bin/claude in WSL:
//
//	{"command": ["wsl.exe", "-d", "Ubuntu", "--cd", "{wslcwd}", "-e", "/home/me/caged-claude/bin/claude"]}
//
// {wslcwd} is the caller's directory as WSL sees it (C:\a -> /mnt/c/a,
// \\wsl.localhost\Ubuntu\home\me -> /home/me) and {cwd} the Windows path. A
// directory outside the cage's workspaces is handled by the cage itself
// (claude.client_dir). Set "logFile" to record each call's directory and
// arguments.
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

type config struct {
	Command []string `json:"command"`
	LogFile string   `json:"logFile,omitempty"`
}

func fail(format string, a ...any) {
	fmt.Fprintf(os.Stderr, "caged claude.exe: "+format+"\n", a...)
	os.Exit(127)
}

// wslPath is the WSL path of a Windows path: drives under /mnt, and the
// distribution's own files (\\wsl.localhost\<distro>\... or \\wsl$\...) as they are.
func wslPath(p string) string {
	p = strings.ReplaceAll(p, "/", `\`)
	lower := strings.ToLower(p)
	for _, prefix := range []string{`\\wsl.localhost\`, `\\wsl$\`, `\\?\unc\wsl.localhost\`, `\\?\unc\wsl$\`} {
		if strings.HasPrefix(lower, prefix) {
			rest := p[len(prefix):]
			if i := strings.Index(rest, `\`); i >= 0 {
				return strings.ReplaceAll(strings.TrimRight(rest[i:], `\`), `\`, "/")
			}
			return "/"
		}
	}
	if len(p) >= 2 && p[1] == ':' {
		rest := strings.TrimRight(strings.ReplaceAll(p[2:], `\`, "/"), "/")
		return "/mnt/" + strings.ToLower(p[:1]) + rest
	}
	return strings.ReplaceAll(p, `\`, "/")
}

func load() config {
	exe, err := os.Executable()
	if err != nil {
		fail("cannot locate itself: %v", err)
	}
	path := strings.TrimSuffix(exe, filepath.Ext(exe)) + ".json"
	raw, err := os.ReadFile(path)
	if err != nil {
		fail("cannot read %s (run ./cage install-windows-shim again): %v", path, err)
	}
	var cfg config
	if err := json.Unmarshal(raw, &cfg); err != nil {
		fail("%s is not valid JSON: %v", path, err)
	}
	if len(cfg.Command) == 0 {
		fail("%s: \"command\" must be a non-empty list", path)
	}
	return cfg
}

func expand(cfg config, cwd string, args []string) []string {
	replace := strings.NewReplacer("{cwd}", cwd, "{wslcwd}", wslPath(cwd))
	argv := make([]string, 0, len(cfg.Command)+len(args))
	for _, part := range cfg.Command {
		argv = append(argv, replace.Replace(part))
	}
	return append(argv, args...)
}

func main() {
	cfg := load()
	cwd, _ := os.Getwd()
	argv := expand(cfg, cwd, os.Args[1:])
	if cfg.LogFile != "" {
		if f, err := os.OpenFile(cfg.LogFile, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600); err == nil {
			line, _ := json.Marshal(argv)
			fmt.Fprintf(f, "cwd=%s argv=%s\n", cwd, line)
			f.Close()
		}
	}
	cmd := exec.Command(argv[0], argv[1:]...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, os.Stdout, os.Stderr
	// The child dies with this process: clients stop claude by killing it.
	tieChildren()
	if err := cmd.Start(); err != nil {
		fail("cannot start %s: %v", argv[0], err)
	}
	err := cmd.Wait()
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		os.Exit(exit.ExitCode())
	}
	if err != nil {
		fail("%v", err)
	}
}
