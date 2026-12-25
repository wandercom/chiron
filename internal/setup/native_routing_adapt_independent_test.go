package setup

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestIndependentNativeCursorSkillCommand(t *testing.T) {
	env := testEnv(t, allComponents())
	real := filepath.Join(env.Opts.Home, ".local", "share", "cursor-agent", "versions", "1", "cursor-agent")
	writeTree(t, filepath.Dir(real), map[string]string{"cursor-agent": "#!/bin/sh\nexit 91\n"})
	must(t, os.Chmod(real, 0755))
	dedicated := env.Opts.LocalBin("cursor-agent")
	must(t, os.MkdirAll(filepath.Dir(dedicated), 0755))
	must(t, os.Symlink(real, dedicated))
	env.searchDirs = []string{filepath.Dir(dedicated)}
	lines := seatPreflight(env, env.Opts.Seats)
	var command string
	for _, line := range lines {
		if strings.HasPrefix(line, "command -v cursor-agent && cursor-agent --version") {
			command = line
			break
		}
	}
	if !strings.Contains(command, "--version # present") && !strings.Contains(command, "--version  # present") {
		t.Fatalf("generated version command missing shell comment boundary: %q", command)
	}
}

func TestIndependentNativeCursorSkillCollisionGuidance(t *testing.T) {
	env := testEnv(t, allComponents())
	foreign := env.Opts.LocalBin("agent")
	writeTree(t, filepath.Dir(foreign), map[string]string{"agent": "#!/bin/sh\nexit 91\n"})
	must(t, os.Chmod(foreign, 0755))
	env.searchDirs = []string{filepath.Dir(foreign)}
	// Never execute generated lines or evaluate shell expansions.
	raw := strings.Join(seatPreflight(env, env.Opts.Seats), "\n")
	for _, line := range strings.Split(raw, "\n") {
		if strings.Contains(line, "cursor-agent") && strings.Contains(line, "curl https://cursor.com/install") {
			t.Fatalf("collision exposed installer: %q", line)
		}
	}
	if !strings.Contains(raw, "cursor-agent") || !(strings.Contains(raw, "another tool") || strings.Contains(raw, "foreign alias occupied")) ||
		!strings.Contains(raw, "preserve") || !strings.Contains(raw, "separately") {
		t.Fatalf("collision lacks actionably distinct identity reason")
	}
}

func TestIndependentNativeCursorForeignFilesRefused(t *testing.T) {
	for _, kind := range []string{"foreign-regular", "foreign-link", "non-executable"} {
		t.Run(kind, func(t *testing.T) {
			env := testEnv(t, allComponents())
			dedicated := env.Opts.LocalBin("cursor-agent")
			must(t, os.MkdirAll(filepath.Dir(dedicated), 0755))
			foreign := filepath.Join(env.Opts.Home, ".grok", "bin", "agent")
			writeTree(t, filepath.Dir(foreign), map[string]string{"agent": "#!/bin/sh\nexit 91\n"})
			must(t, os.Chmod(foreign, 0755))
			if kind == "foreign-link" {
				must(t, os.Symlink(foreign, dedicated))
			} else {
				must(t, os.WriteFile(dedicated, []byte("#!/bin/sh\nexit 92\n"), 0600))
				if kind == "foreign-regular" {
					must(t, os.Chmod(dedicated, 0755))
				}
			}
			env.searchDirs = []string{filepath.Dir(dedicated)}
			// The setup fixture intercepts any installer; never execute this unknown file.
			calls := recordShell(env)
			step := cursorInstallStep{}
			if isCursorAgent(dedicated) {
				t.Error("foreign identity accepted")
			}
			if st, _, err := step.Check(context.Background(), env); err != nil || st != StatusSkipped {
				t.Errorf("foreign setup status=%v err=%v", st, err)
			}
			if err := step.Apply(context.Background(), env); err == nil || len(*calls) != 0 {
				t.Errorf("foreign direct apply did not refuse with zero commands: %v %v", err, *calls)
			}
			for _, next := range MissingSeatTools(env) {
				if strings.Contains(next.Title, "Cursor") && len(next.Cmds) != 0 {
					t.Errorf("foreign identity offered installer: %+v", next)
				}
			}
		})
	}
}

func TestIndependentNativeCursorVendorExecutablePositive(t *testing.T) {
	env := testEnv(t, allComponents())
	real := filepath.Join(env.Opts.Home, ".local", "share", "cursor-agent", "versions", "1", "cursor-agent")
	writeTree(t, filepath.Dir(real), map[string]string{"cursor-agent": "#!/bin/sh\nexit 91\n"})
	must(t, os.Chmod(real, 0755))
	dedicated := env.Opts.LocalBin("cursor-agent")
	must(t, os.MkdirAll(filepath.Dir(dedicated), 0755))
	must(t, os.Symlink(real, dedicated))
	env.searchDirs = []string{filepath.Dir(dedicated)}
	calls := recordShell(env)
	if !isCursorAgent(dedicated) {
		t.Fatal("valid vendor distribution rejected")
	}
	if st, _, err := (cursorInstallStep{}).Check(context.Background(), env); err != nil || st != StatusDone {
		t.Fatalf("native distribution not ready: %v %v", st, err)
	}
	if err := (cursorInstallStep{}).Apply(context.Background(), env); err != nil || len(*calls) != 0 {
		t.Fatalf("existing native distribution triggered install: %v %v", err, *calls)
	}
}
