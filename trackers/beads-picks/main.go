// SPDX-License-Identifier: Apache-2.0
// Record and settle a Dotdiw pick under the embedded Beads writer gates.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"syscall"

	"github.com/steveyegge/beads"
	"github.com/steveyegge/beads/internal/storage/issueops"
	"github.com/steveyegge/beads/internal/validation"
	"gopkg.in/yaml.v3"
)

type selectiveCloser interface {
	CloseIssueExcludingChildren(context.Context, string, string, string, []string) error
}

type checkedTransaction interface {
	CloseIssueChecked(context.Context, string, string, string) error
	CloseIssueExcluding(context.Context, string, string, string, []string, []string) error
}

type dependencyEvidenceTransaction interface {
	PickDependencyEvents(context.Context, []string) (map[string]string, error)
	PickRelationshipRevisions(context.Context, []string) (map[string]string, error)
}

type snapshotItem struct {
	*beads.Issue
	Revision           string `json:"revision"`
	DependencyEvents   string `json:"dependencyEvents"`
	ChildRevision      string `json:"childRevision"`
	ParentRevision     string `json:"parentRevision"`
	DependencyRevision string `json:"dependencyRevision"`
}

type plan struct {
	Owner    string            `json:"owner"`
	Identity string            `json:"identity"`
	Report   map[string]string `json:"report"`
}

type activation struct {
	Owner string                                `json:"owner"`
	Guard string                                `json:"guard"`
	Roles map[string]map[string]json.RawMessage `json:"roles"`
	Needs map[string][]string                   `json:"needs"`
}

type workPlan struct {
	Item              string                     `json:"item"`
	Reason            *string                    `json:"reason"`
	Fields            map[string]any             `json:"fields"`
	Metadata          map[string]json.RawMessage `json:"metadata"`
	Choice            *workChoice                `json:"choice"`
	Reopen            []string                   `json:"reopen"`
	ExcludedChildren  []string                   `json:"excludedChildren"`
	ExcludedCallNeeds []string                   `json:"excludedCallNeeds"`
}

type workChoice struct {
	Key     string `json:"key"`
	Basis   string `json:"basis"`
	Outcome string `json:"outcome,omitempty"`
	Reopen  bool   `json:"reopen,omitempty"`
}

func lock(path string) (*os.File, error) {
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(file.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		file.Close()
		return nil, fmt.Errorf("Beads writer gate unavailable: %w", err)
	}
	return file, nil
}

func issueMetadata(issue *beads.Issue) (map[string]json.RawMessage, map[string]json.RawMessage, error) {
	var metadata, owned map[string]json.RawMessage
	if err := json.Unmarshal(issue.Metadata, &metadata); err != nil {
		return nil, nil, err
	}
	if err := json.Unmarshal(metadata["dotdiw"], &owned); err != nil {
		return nil, nil, err
	}
	return metadata, owned, nil
}

func snapshot(ctx context.Context, tx beads.Transaction) (map[string]snapshotItem, error) {
	evidence, ok := tx.(dependencyEvidenceTransaction)
	if !ok {
		return nil, errors.New("the native store cannot read dependency evidence")
	}
	rows, err := tx.SearchIssues(ctx, "", beads.IssueFilter{
		IncludeDependencies: true,
		SkipCounts:          true,
	})
	if err != nil {
		return nil, err
	}
	items := make(map[string]snapshotItem, len(rows))
	allIDs := make([]string, 0, len(rows))
	for _, row := range rows {
		allIDs = append(allIDs, row.ID)
	}
	relationships, err := evidence.PickRelationshipRevisions(ctx, allIDs)
	if err != nil {
		return nil, err
	}
	for batch := range slices.Chunk(rows, 256) {
		ids := make([]string, 0, len(batch))
		for _, row := range batch {
			ids = append(ids, row.ID)
		}
		stamps, err := evidence.PickDependencyEvents(ctx, ids)
		if err != nil {
			return nil, err
		}
		for _, row := range batch {
			items[row.ID] = snapshotItem{
				Issue: row, Revision: fmt.Sprint(row.RowVersion), DependencyEvents: stamps[row.ID],
				ChildRevision: relationships["children/"+row.ID], ParentRevision: relationships["parent/"+row.ID],
				DependencyRevision: relationships["needs/"+row.ID],
			}
		}
	}
	return items, nil
}

func parentOf(item snapshotItem, owner string) bool {
	return slices.ContainsFunc(item.Dependencies, func(edge *beads.Dependency) bool {
		return edge.Type == "parent-child" && edge.DependsOnID == owner
	})
}

func blocks(item snapshotItem, need string) bool {
	return slices.ContainsFunc(item.Dependencies, func(edge *beads.Dependency) bool {
		return edge.Type == "blocks" && edge.DependsOnID == need
	})
}

func hasRole(actual, expected map[string]json.RawMessage) bool {
	for key, wanted := range expected {
		var stored, declared any
		if json.Unmarshal(wanted, &declared) != nil || json.Unmarshal(actual[key], &stored) != nil ||
			!reflect.DeepEqual(stored, declared) {
			return false
		}
	}
	return true
}

func activate(ctx context.Context, tx beads.Transaction, request activation, actor string) error {
	closer, supported := tx.(checkedTransaction)
	if !supported {
		return errors.New("the native writer cannot release a pour guard atomically")
	}
	items, err := snapshot(ctx, tx)
	if err != nil {
		return err
	}
	owner, guard := items[request.Owner], items[request.Guard]
	if owner.Issue == nil || owner.IssueType != "molecule" || owner.Status == beads.StatusClosed ||
		guard.Issue == nil || guard.IssueType != "task" || request.Owner == request.Guard ||
		len(request.Roles) < 2 || !blocks(owner, request.Guard) {
		return errors.New("could not verify the exact pick run and its guard")
	}
	metadata, rootRole, err := issueMetadata(owner.Issue)
	var rootGuard string
	if err != nil || !hasRole(rootRole, request.Roles[request.Owner]) ||
		len(request.Roles[request.Owner]) == 0 || json.Unmarshal(rootRole["guard"], &rootGuard) != nil ||
		rootGuard != request.Guard {
		return errors.New("the pick run no longer has its poured role")
	}
	_, guardRole, err := issueMetadata(guard.Issue)
	var guardKind, guardRun string
	if err != nil || json.Unmarshal(guardRole["kind"], &guardKind) != nil || guardKind != "guard" ||
		json.Unmarshal(guardRole["run"], &guardRun) != nil || guardRun != request.Owner {
		return errors.New("could not verify the owning run of the guard")
	}
	var published bool
	if json.Unmarshal(rootRole["whole"], &published) != nil || published != (guard.Status == beads.StatusClosed) ||
		(published && guard.CloseReason != "poured whole") {
		return errors.New("the guard and pick inventory disagree about activation")
	}
	var inventory struct {
		Identity string   `json:"pickIdentity"`
		Members  []string `json:"members"`
		Picks    []string `json:"pickInventory"`
	}
	if json.Unmarshal(rootRole["picks"], &inventory) != nil || inventory.Identity == "" ||
		len(inventory.Picks) == 0 || len(inventory.Members)+1 != len(request.Roles) {
		return errors.New("could not verify the complete declared pick inventory")
	}
	verified := map[string]bool{request.Owner: true, request.Guard: true}
	var picks []string
	for _, key := range inventory.Members {
		member := items[key]
		if verified[key] || member.Issue == nil || member.IssueType != "task" ||
			(!published && member.Status == beads.StatusClosed) ||
			!parentOf(member, owner.ID) || !blocks(member, request.Guard) {
			return fmt.Errorf("could not verify the guarded member %s", key)
		}
		_, role, err := issueMetadata(member.Issue)
		var run string
		if err != nil || len(request.Roles[key]) == 0 || !hasRole(role, request.Roles[key]) ||
			json.Unmarshal(role["run"], &run) != nil || run != request.Owner {
			return fmt.Errorf("could not verify the poured role of %s", key)
		}
		for _, required := range request.Needs[key] {
			if !blocks(member, required) {
				return fmt.Errorf("%s lost its poured requirement %s", key, required)
			}
		}
		var pick struct {
			Condition string `json:"pick"`
		}
		if json.Unmarshal(role["picks"], &pick) != nil {
			return fmt.Errorf("could not verify the pick information of %s", key)
		}
		if pick.Condition != "" {
			picks = append(picks, key)
		}
		verified[key] = true
	}
	slices.Sort(picks)
	slices.Sort(inventory.Picks)
	if !slices.Equal(picks, inventory.Picks) {
		return errors.New("the native picks differ from the declared inventory")
	}
	for key, item := range items {
		if verified[key] {
			continue
		}
		_, role, err := issueMetadata(item.Issue)
		var run string
		if parentOf(item, owner.ID) ||
			(err == nil && json.Unmarshal(role["run"], &run) == nil && run == owner.ID) {
			return fmt.Errorf("%s is an unexpected member of %s", key, owner.ID)
		}
	}
	if published {
		return nil
	}
	rootRole["whole"] = json.RawMessage("true")
	metadata["dotdiw"], err = json.Marshal(rootRole)
	if err != nil {
		return err
	}
	combined, err := json.Marshal(metadata)
	if err != nil {
		return err
	}
	if err := tx.UpdateIssue(ctx, owner.ID, map[string]any{"metadata": string(combined)}, actor); err != nil {
		return err
	}
	return closer.CloseIssueChecked(ctx, guard.ID, "poured whole", actor)
}

func saveReport(ctx context.Context, tx beads.Transaction, items map[string]snapshotItem, decision plan, actor string) ([]string, error) {
	report := decision.Report
	pick := report["item"]
	outcome := report["result"]
	if pick == decision.Owner || report["basis"] == "" || !slices.Contains([]string{"pass", "filter-out", "undetermined"}, outcome) {
		return nil, errors.New("invalid pick report")
	}
	owner, target := items[decision.Owner], items[pick]
	if owner.Issue == nil || owner.IssueType != "molecule" || target.Issue == nil || target.IssueType != "task" {
		return nil, errors.New("could not confirm the exact molecule and pick task")
	}
	metadata, owned, err := issueMetadata(owner.Issue)
	if err != nil {
		return nil, err
	}
	var inventory map[string]json.RawMessage
	var pickRun struct {
		Identity   string              `json:"pickIdentity"`
		Picks      []string            `json:"pickInventory"`
		Members    []string            `json:"members"`
		Reports    []map[string]string `json:"pickReports"`
		FilteredBy string              `json:"filteredBy"`
	}
	var guard, run string
	var whole bool
	_, targetOwned, targetErr := issueMetadata(target.Issue)
	if json.Unmarshal(owned["picks"], &inventory) != nil ||
		json.Unmarshal(owned["picks"], &pickRun) != nil ||
		json.Unmarshal(owned["guard"], &guard) != nil ||
		json.Unmarshal(owned["whole"], &whole) != nil ||
		targetErr != nil || json.Unmarshal(targetOwned["run"], &run) != nil ||
		pickRun.Identity == "" || pickRun.Identity != decision.Identity || run != decision.Owner ||
		!slices.Contains(pickRun.Picks, pick) || !slices.Contains(pickRun.Members, pick) ||
		items[guard].Issue == nil || items[guard].Status != beads.StatusClosed || !whole {
		return nil, errors.New("could not verify the activated pick inventory")
	}
	var skipped []string
	if outcome == "filter-out" {
		for _, key := range pickRun.Members {
			member := items[key]
			if member.Issue == nil {
				return nil, fmt.Errorf("could not verify member %s", key)
			}
			_, role, err := issueMetadata(member.Issue)
			var run string
			if err != nil || json.Unmarshal(role["run"], &run) != nil || run != decision.Owner {
				return nil, fmt.Errorf("could not verify the owning run of %s", key)
			}
			if key != pick && parentOf(member, decision.Owner) {
				skipped = append(skipped, key)
			}
		}
		if pickRun.FilteredBy != "" && pickRun.FilteredBy != pick {
			return nil, errors.New("a different pick already ended the run")
		}
	}
	for _, recorded := range pickRun.Reports {
		if recorded["item"] != pick || recorded["basis"] != report["basis"] {
			continue
		}
		if recorded["result"] != "undetermined" {
			if recorded["result"] != outcome {
				return nil, errors.New("that basis already has a terminal report")
			}
			return skipped, nil
		}
		if reflect.DeepEqual(recorded, report) {
			return skipped, nil
		}
	}
	if pickRun.FilteredBy != "" {
		return nil, errors.New("the run has already been filtered")
	}
	inventory["pickReports"], err = json.Marshal(append(pickRun.Reports, report))
	if err != nil {
		return nil, err
	}
	if outcome == "filter-out" {
		inventory["filteredBy"], err = json.Marshal(pick)
		if err != nil {
			return nil, err
		}
	}
	owned["picks"], err = json.Marshal(inventory)
	if err != nil {
		return nil, err
	}
	metadata["dotdiw"], err = json.Marshal(owned)
	if err != nil {
		return nil, err
	}
	combined, err := json.Marshal(metadata)
	if err != nil {
		return nil, err
	}
	return skipped, tx.UpdateIssue(ctx, decision.Owner, map[string]any{"metadata": string(combined)}, actor)
}

func withStore(dir string, requireHistory bool, run func(context.Context, beads.Storage, selectiveCloser) error) error {
	dir, err := filepath.EvalSymlinks(dir)
	if err != nil {
		return err
	}
	data, err := os.ReadFile(filepath.Join(dir, "metadata.json"))
	if err != nil {
		return err
	}
	var config struct {
		Mode string `json:"dolt_mode"`
	}
	if json.Unmarshal(data, &config) != nil || config.Mode != "embedded" {
		return errors.New("pick settlement requires the embedded Beads writer")
	}
	for _, name := range []string{dir + ".gate.lock", filepath.Join(dir, "embeddeddolt.gate.lock")} {
		gate, err := lock(name)
		if err != nil {
			return err
		}
		defer gate.Close()
	}

	ctx := context.Background()
	store, err := beads.OpenBestAvailable(ctx, dir)
	if err != nil {
		return err
	}
	defer store.Close()
	if requireHistory {
		var settings struct {
			Enabled bool  `yaml:"events-journal"`
			Prune   *bool `yaml:"events-journal-auto-prune"`
		}
		data, err := os.ReadFile(filepath.Join(dir, "config.yaml"))
		journal, supported := store.(interface{ SetEventsJournalEnabled(bool) })
		if err != nil || yaml.Unmarshal(data, &settings) != nil || !settings.Enabled ||
			settings.Prune == nil || *settings.Prune || !supported {
			return errors.New("pick settlement requires retained native Beads relationship history")
		}
		journal.SetEventsJournalEnabled(true)
	}
	closer, supported := store.(selectiveCloser)
	if !supported {
		return errors.New("the native store cannot settle a filtered run")
	}
	return run(ctx, store, closer)
}

func activateRun(dir, actor string, input io.Reader, output io.Writer) error {
	var request activation
	if err := json.NewDecoder(input).Decode(&request); err != nil {
		return err
	}
	return withStore(dir, true, func(ctx context.Context, store beads.Storage, _ selectiveCloser) error {
		history, ok := store.(interface{ InstallPickRelationshipHistory(context.Context) error })
		if !ok {
			return errors.New("the native store cannot retain dependency evidence")
		}
		if err := history.InstallPickRelationshipHistory(ctx); err != nil {
			return err
		}
		if err := store.RunInTransaction(ctx, "Activate Dotdiw pick run", func(tx beads.Transaction) error {
			return activate(ctx, tx, request, actor)
		}); err != nil {
			return err
		}
		return json.NewEncoder(output).Encode("activated")
	})
}

func record(ctx context.Context, store beads.Storage, closer selectiveCloser, actor string, input io.Reader, output io.Writer) error {
	dec, enc := json.NewDecoder(input), json.NewEncoder(output)
	var decision *plan
	var skipped []string
	if err := store.RunInTransaction(ctx, "Record Dotdiw pick report", func(tx beads.Transaction) error {
		items, err := snapshot(ctx, tx)
		if err != nil {
			return err
		}
		if err := enc.Encode(items); err != nil {
			return err
		}
		if err := dec.Decode(&decision); err != nil || decision == nil {
			return err
		}
		skipped, err = saveReport(ctx, tx, items, *decision, actor)
		return err
	}); err != nil || decision == nil {
		return err
	}
	if err := enc.Encode("recorded"); err != nil {
		return err
	}
	var settle bool
	if err := dec.Decode(&settle); err != nil || !settle {
		return err
	}
	pick, outcome := decision.Report["item"], decision.Report["result"]
	if outcome == "undetermined" {
		issue, err := store.GetIssue(ctx, pick)
		if err != nil {
			return err
		}
		if issue == nil || issue.ID != pick {
			return errors.New("could not confirm the exact undetermined pick")
		}
		if issue.Status == beads.StatusClosed {
			if err := store.ReopenIssue(ctx, pick, "pick undetermined", actor); err != nil {
				return err
			}
			issue, err = store.GetIssue(ctx, pick)
			if err != nil {
				return err
			}
			if issue == nil || issue.ID != pick || issue.Status == beads.StatusClosed {
				return errors.New("could not confirm the undetermined pick was reopened")
			}
		}
		return enc.Encode(map[string]string{"item": pick, "status": string(issue.Status)})
	}
	if _, err := store.CloseIssueChecked(ctx, pick, actor, beads.CloseIssueOptions{Reason: "pick " + outcome}); err != nil {
		return err
	}
	if outcome == "filter-out" {
		if err := closer.CloseIssueExcludingChildren(ctx, decision.Owner, actor, "not applicable", skipped); err != nil {
			return err
		}
	}
	return enc.Encode("settled")
}

func writeChoice(ctx context.Context, tx beads.Transaction, actor string, rows map[string]snapshotItem, decision *workPlan) error {
	choice := decision.Choice
	metadata, role, err := issueMetadata(rows[decision.Item].Issue)
	if err != nil {
		return err
	}
	var definition struct{ Options []string }
	if json.Unmarshal(role["choice"], &definition) != nil || choice.Key == "" || choice.Basis == "" ||
		(choice.Reopen && choice.Outcome != "") || (!choice.Reopen && !slices.Contains(definition.Options, choice.Outcome)) {
		return errors.New("could not verify the choice write")
	}
	key := "dotdiw_choice." + choice.Key
	if _, exists := metadata[key]; exists {
		return errors.New("the choice write already exists")
	}
	for _, id := range decision.Reopen {
		if row := rows[id]; row.Issue == nil || row.IsTemplate {
			return fmt.Errorf("could not verify the work to reopen: %s", id)
		}
		if err := tx.UpdateIssue(ctx, id, map[string]any{"status": "open"}, actor); err != nil {
			return err
		}
	}
	record, err := json.Marshal(choice)
	if err != nil {
		return err
	}
	metadata[key] = record
	merged, err := json.Marshal(metadata)
	if err != nil {
		return err
	}
	return tx.UpdateIssue(ctx, decision.Item, map[string]any{"metadata": string(merged)}, actor)
}

func closeWork(ctx context.Context, tx beads.Transaction, actor string, rows map[string]snapshotItem, decision *workPlan) error {
	closer, supported := tx.(checkedTransaction)
	item := rows[decision.Item]
	if !supported || item.IssueType == "gate" || item.AwaitType != "" {
		return errors.New("the managed writer cannot check this native close")
	}
	for _, id := range decision.ExcludedChildren {
		if child := rows[id]; child.Issue == nil || !parentOf(child, item.ID) {
			return fmt.Errorf("could not verify excluded native child %s", id)
		}
	}
	for _, id := range decision.ExcludedCallNeeds {
		child := rows[id]
		if child.Issue == nil || !blocks(item, id) {
			return fmt.Errorf("could not verify excluded call requirement %s", id)
		}
		_, role, err := issueMetadata(child.Issue)
		var caller string
		if err != nil || json.Unmarshal(role["within"], &caller) != nil || caller != item.ID {
			return fmt.Errorf("could not confirm %s belongs to this call", id)
		}
	}
	return closer.CloseIssueExcluding(ctx, item.ID, *decision.Reason, actor, decision.ExcludedChildren, decision.ExcludedCallNeeds)
}

func work(ctx context.Context, store beads.Storage, actor string, input io.Reader, output io.Writer) error {
	ready, err := store.GetReadyWork(ctx, beads.WorkFilter{Status: beads.StatusOpen})
	if err != nil {
		return err
	}
	ids := make([]string, 0, len(ready))
	for _, row := range ready {
		ids = append(ids, row.ID)
	}
	dec, enc := json.NewDecoder(input), json.NewEncoder(output)
	var changed *snapshotItem
	if err := store.RunInTransaction(ctx, "Record Dotdiw managed work", func(tx beads.Transaction) error {
		rows, err := snapshot(ctx, tx)
		if err != nil {
			return err
		}
		if err := enc.Encode(map[string]any{"items": rows, "ready": ids}); err != nil {
			return err
		}
		var decision *workPlan
		if err := dec.Decode(&decision); err != nil || decision == nil {
			return err
		}
		before := rows[decision.Item]
		operations := 0
		for _, supplied := range []bool{decision.Reason != nil, len(decision.Fields) != 0, len(decision.Metadata) != 0, decision.Choice != nil} {
			if supplied {
				operations++
			}
		}
		if before.Issue == nil || operations != 1 {
			return errors.New("could not confirm the exact managed work and its requested operation")
		}
		if decision.Choice != nil {
			if err := writeChoice(ctx, tx, actor, rows, decision); err != nil {
				return err
			}
		} else if decision.Reason != nil {
			if err := closeWork(ctx, tx, actor, rows, decision); err != nil {
				return err
			}
		} else if len(decision.Metadata) != 0 {
			metadata := make(map[string]json.RawMessage)
			if len(before.Metadata) > 0 && string(before.Metadata) != "null" {
				if err := json.Unmarshal(before.Metadata, &metadata); err != nil {
					return err
				}
			}
			for key, value := range decision.Metadata {
				if key != "dotdiw_revision" && !strings.HasPrefix(key, "dotdiw_value.") {
					return fmt.Errorf("unsupported managed metadata %s", key)
				}
				if string(value) == "null" {
					delete(metadata, key)
				} else {
					metadata[key] = value
				}
			}
			merged, err := json.Marshal(metadata)
			if err != nil {
				return err
			}
			if err := tx.UpdateIssue(ctx, decision.Item, map[string]any{"metadata": string(merged)}, actor); err != nil {
				return err
			}
		} else {
			if before.Status != beads.StatusInProgress && !slices.Contains(ids, decision.Item) {
				return errors.New("the Beads work is no longer ready")
			}
			for field := range decision.Fields {
				if !slices.Contains([]string{"status", "assignee", "title", "priority"}, field) {
					return fmt.Errorf("unsupported managed field %s", field)
				}
			}
			if assignee, ok := decision.Fields["assignee"].(string); ok {
				pools := func() []string {
					config, _ := tx.GetConfig(ctx, "claim.pools")
					return issueops.ParseClaimPools(config)
				}
				if err := validation.AssigneeNotStolen(actor, assignee, pools, false)(decision.Item, before.Issue); err != nil {
					return err
				}
			}
			if err := tx.UpdateIssue(ctx, decision.Item, decision.Fields, actor); err != nil {
				return err
			}
		}
		row, err := tx.GetIssue(ctx, decision.Item)
		if err != nil {
			return err
		}
		if row == nil || row.ID != decision.Item {
			return errors.New("could not confirm the managed write")
		}
		row.Dependencies = before.Dependencies
		changed = &snapshotItem{row, fmt.Sprint(row.RowVersion), before.DependencyEvents, before.ChildRevision, before.ParentRevision, before.DependencyRevision}
		return nil
	}); err != nil || changed == nil {
		return err
	}
	return enc.Encode(changed)
}

func main() {
	var err error
	switch {
	case len(os.Args) == 3 && os.Args[1] == "probe":
		err = withStore(os.Args[2], false, func(ctx context.Context, store beads.Storage, _ selectiveCloser) error {
			if err := store.RunInTransaction(ctx, "Check the Dotdiw pick writer", func(tx beads.Transaction) error {
				if _, supported := tx.(checkedTransaction); !supported {
					return errors.New("the native store cannot check managed work")
				}
				if _, supported := tx.(dependencyEvidenceTransaction); !supported {
					return errors.New("the native store cannot read dependency evidence")
				}
				return nil
			}); err != nil {
				return err
			}
			_, err := fmt.Fprintln(os.Stdout, "beads-1.4.0-rc.4-picks-v7")
			return err
		})
	case len(os.Args) == 4 && os.Args[1] == "activate" && os.Args[3] != "":
		err = activateRun(os.Args[2], os.Args[3], os.Stdin, os.Stdout)
	case len(os.Args) == 4 && os.Args[1] == "work" && os.Args[3] != "":
		err = withStore(os.Args[2], true, func(ctx context.Context, store beads.Storage, _ selectiveCloser) error {
			return work(ctx, store, os.Args[3], os.Stdin, os.Stdout)
		})
	case len(os.Args) == 3 && os.Args[2] != "":
		err = withStore(os.Args[1], true, func(ctx context.Context, store beads.Storage, closer selectiveCloser) error {
			return record(ctx, store, closer, os.Args[2], os.Stdin, os.Stdout)
		})
	default:
		fmt.Fprintln(os.Stderr, "usage: dotdiw-beads-picks [activate|work] <beads-directory> <actor> | probe <beads-directory>")
		os.Exit(2)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
