package setup

import (
	"context"
	"os"
	"path/filepath"
	"testing"
)

// No installer runs: testEnv has a synthetic command port, and both symlinks
// are inside a disposable home. Apply must refuse collision even when called
// without a preceding Check.
func TestIndependentCursorInstallPreservesForeignAlias(t *testing.T) {
	env := testEnv(t, allComponents())
	generic := env.Opts.LocalBin("agent")
	dedicated := env.Opts.LocalBin("cursor-agent")
	foreign := filepath.Join(env.Opts.Home, ".grok", "bin", "agent")
	writeTree(t, filepath.Dir(foreign), map[string]string{"agent": "#!/bin/sh\nexit 91\n"})
	must(t, os.Chmod(foreign, 0755))
	must(t, os.MkdirAll(filepath.Dir(generic), 0755))
	must(t, os.Symlink(foreign, generic))
	env.searchDirs = []string{filepath.Dir(generic)}
	calls := recordShell(env)
	step := cursorInstallStep{}
	if err := step.Apply(context.Background(), env); err == nil || len(*calls) != 0 {
		t.Fatalf("collision must refuse before any command: %v %v", err, *calls)
	}
	native := filepath.Join(env.Opts.Home, ".local", "share", "cursor-agent", "versions", "1", "cursor-agent")
	writeTree(t, filepath.Dir(native), map[string]string{"cursor-agent": "#!/bin/sh\nexit 92\n"})
	must(t, os.Chmod(native, 0755))
	must(t, os.Symlink(native, dedicated))
	if st, _, err := step.Check(context.Background(), env); err != nil || st != StatusDone {
		t.Fatalf("dedicated native plus foreign generic must be usable: %v %v", st, err)
	}
	if err := step.Apply(context.Background(), env); err != nil || len(*calls) != 0 {
		t.Fatalf("already installed native must not invoke installer: %v %v", err, *calls)
	}
	if target, err := os.Readlink(generic); err != nil || target != foreign {
		t.Fatalf("foreign alias changed: %v %v", target, err)
	}
	must(t, os.Remove(dedicated))
	must(t, os.Symlink(foreign, dedicated))
	if st, _, err := step.Check(context.Background(), env); err != nil || st != StatusSkipped {
		t.Fatalf("foreign dedicated identity must refuse: %v %v", st, err)
	}
	if err := step.Apply(context.Background(), env); err == nil || len(*calls) != 0 {
		t.Fatalf("foreign dedicated must not invoke installer: %v %v", err, *calls)
	}
}
