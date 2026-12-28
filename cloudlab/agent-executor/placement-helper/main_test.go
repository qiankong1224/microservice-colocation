package main

import (
	"github.com/google/ax/internal/substrate"
	ate "go.ate.dev/substrate/api/ateapi/v1"
	"testing"
)

func TestRejectUnownedTargets(t *testing.T) {
	for _, input := range [][2]string{{"other-task", "node1"}, {"coloc-123456789abc", "node0"}, {"coloc-123456789abc", "node6"}, {"coloc-123456789abc;rm", "node1"}} {
		if _, err := template(input[0], input[1]); err == nil {
			t.Fatalf("accepted invalid target %v", input)
		}
	}
}
func TestFifthPhysicalWorker(t *testing.T) {
	tpl, err := template("coloc-123456789abc", "node5")
	if err != nil {
		t.Fatal(err)
	}
	if tpl.GetWorkerSelector().GetMatchLabels()[label] != "node5" {
		t.Fatal("fifth worker selector missing")
	}
	if err := execute("create", "coloc-123456789abc", "node1", "node5"); err == nil {
		t.Fatal("non-frozen worker set accepted")
	}
}
func TestPreserveRunnerWorkspaceTrustAndResources(t *testing.T) {
	tpl, err := template("coloc-123456789abc", "node2")
	if err != nil {
		t.Fatal(err)
	}
	if tpl.GetWorkerSelector().GetMatchLabels()[label] != "node2" {
		t.Fatal("placement selector missing")
	}
	if tpl.Containers[0].Image != image || tpl.Containers[0].Command[0] != "/opt/ax/ax-task-runner" {
		t.Fatal("runner contract differs")
	}
	if tpl.Containers[0].WakeupProbe.GetHttpGet().GetPath() != "/readyz" {
		t.Fatal("ready probe differs")
	}
	volumes := map[string]bool{}
	for _, v := range tpl.Volumes {
		volumes[v.Name] = true
	}
	for _, name := range []string{"workspace", "egress-trust-bundle", substrate.RunnerVolumeName} {
		if !volumes[name] {
			t.Fatalf("required volume missing: %s", name)
		}
	}
	if tpl.Resources.Limits.MemoryBytes != 512*1024*1024 || tpl.Resources.Limits.CpuMillicores != 500 {
		t.Fatal("resource budget differs")
	}
	if tpl.SnapshotConfig.PreferredFidelity != ate.SnapshotFidelity_SNAPSHOT_FIDELITY_ROOTFS {
		t.Fatal("snapshot contract differs")
	}
}
