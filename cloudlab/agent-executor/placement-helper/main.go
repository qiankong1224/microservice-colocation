// Native Substrate placement adapter. The pinned AX template contract is kept;
// only the documented WorkerPool label selector is added.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/google/ax/internal/substrate"
	ate "go.ate.dev/substrate/api/ateapi/v1"
)

const image = "docker.io/library/python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
const runner = "ghcr.io/google/ax/ax-runner-volume@sha256:ac849f8357ac5b412d2d35d9076ef94b00557399d95c52c62353954e2101be07"
const label = "cloudlab-colocation-node"

func template(runID, node string) (*ate.ActorTemplate, error) {
	if !regexp.MustCompile(`^coloc-[0-9a-f]{12}$`).MatchString(runID) || !regexp.MustCompile(`^node[1-5]$`).MatchString(node) {
		return nil, fmt.Errorf("invalid owned run ID or worker node")
	}
	t := substrate.BuildActorTemplate("default", runID+"-"+node, image, nil, nil, "", &ate.ResourceRequirements{
		Limits: &ate.Resources{CpuMillicores: 500, MemoryBytes: 512 * 1024 * 1024},
	})
	t.SnapshotConfig.PreferredFidelity = ate.SnapshotFidelity_SNAPSHOT_FIDELITY_ROOTFS
	substrate.MountRunnerVolume(t, runner)
	t.WorkerSelector = &ate.Selector{MatchLabels: map[string]string{label: node}}
	return t, nil
}

func execute(action, runID string, nodes ...string) error {
	if action != "create" && action != "delete" {
		return fmt.Errorf("unsupported action")
	}
	if len(nodes) == 0 {
		nodes = []string{"node1", "node2"}
	}
	joined := strings.Join(nodes, ",")
	if joined != "node1,node2" && joined != "node1,node2,node3,node4,node5" {
		return fmt.Errorf("explicit two/five worker set required")
	}
	client, err := substrate.NewClientWithOptions(substrate.ClientOptions{})
	if err != nil {
		return err
	}
	defer client.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	// A clean AX installation has not necessarily created its lazy default
	// Substrate atespace yet. Do not depend on a previous smoke/LLM task.
	if action == "create" {
		if err := client.EnsureAtespace(ctx, "default"); err != nil {
			return err
		}
	}
	for _, node := range nodes {
		spec, err := template(runID, node)
		if err != nil {
			return err
		}
		if action == "delete" {
			if err := client.DeleteActorTemplate(ctx, "default", spec.Metadata.Name); err != nil {
				return err
			}
			if err := json.NewEncoder(os.Stdout).Encode(map[string]any{"action": "deleted", "name": spec.Metadata.Name}); err != nil {
				return err
			}
			continue
		}
		got, err := client.EnsureActorTemplate(ctx, spec)
		if err != nil {
			return err
		}
		if len(got.GetContainers()) != 1 || got.GetWorkerSelector().GetMatchLabels()[label] != spec.WorkerSelector.MatchLabels[label] || got.GetContainers()[0].GetImage() != image {
			return fmt.Errorf("existing template differs; refusing reuse")
		}
		if err := json.NewEncoder(os.Stdout).Encode(map[string]any{"action": "created", "name": got.Metadata.Name,
			"uid": got.Metadata.Uid, "selector": got.WorkerSelector.GetMatchLabels(), "image": image, "runner_volume": runner}); err != nil {
			return err
		}
	}
	return nil
}

func main() {
	action := flag.String("action", "", "create/delete owned templates")
	run := flag.String("run-id", "", "owned coloc-<12 hex> run ID")
	nodes := flag.String("nodes", "node1,node2", "explicit worker node set")
	flag.Parse()
	if _, err := template(*run, "node1"); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	if err := execute(*action, *run, strings.Split(*nodes, ",")...); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
