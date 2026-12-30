// SPDX-License-Identifier: Apache-2.0
// Record and settle a Dotdiw pick under the embedded Beads writer gates.
package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"syscall"
	"time"

	"github.com/steveyegge/beads"
	"github.com/steveyegge/beads/internal/config"
	"github.com/steveyegge/beads/internal/configfile"
	"github.com/steveyegge/beads/internal/migration"
	"github.com/steveyegge/beads/internal/storage"
	"github.com/steveyegge/beads/internal/storage/embeddeddolt"
	"github.com/steveyegge/beads/internal/storage/issueops"
	"github.com/steveyegge/beads/internal/types"
	"github.com/steveyegge/beads/internal/utils"
	"github.com/steveyegge/beads/internal/validation"
	publicops "github.com/steveyegge/beads/issueops"
	"gopkg.in/yaml.v3"
)

type selectiveCloser interface {
	CloseIssueExcludingChildren(context.Context, string, string, string, []string) error
}

type checkedTransaction interface {
	CloseIssueChecked(context.Context, string, string, string) error
	CloseIssueExcluding(context.Context, string, string, string, string, []string, []string) error
	ActiveWaitsFor(context.Context, string) ([]string, error)
}

type dependencyEvidenceTransaction interface {
	PickDependencyEvents(context.Context, []string) (map[string]string, error)
	PickRelationshipHistoryAvailable(context.Context) (bool, error)
	PickRelationshipRevisions(context.Context, []string) (map[string]string, error)
}

type managedClaimTransaction interface {
	ClaimManagedWork(context.Context, string, string) error
}

type managedReadinessTransaction interface {
	ReadyManagedWork(context.Context, beads.WorkFilter) ([]*beads.Issue, error)
}

const workProtocol = 32

var errWorkNotAuthorized = errors.New("managed work was not authorized")

type snapshotItem struct {
	*beads.Issue
	Revision           string   `json:"revision"`
	DependencyEvents   string   `json:"dependencyEvents"`
	ChildRevision      string   `json:"childRevision"`
	ParentRevision     string   `json:"parentRevision"`
	DependencyRevision string   `json:"dependencyRevision"`
	RetiredNeeds       []string `json:"retiredNeeds,omitempty"`
}

type plan struct {
	Owner    string            `json:"owner"`
	Identity string            `json:"identity"`
	Report   map[string]string `json:"report"`
}

type activation struct {
	Owner     string                                `json:"owner"`
	Guard     string                                `json:"guard"`
	GuardRole map[string]json.RawMessage            `json:"guardRole"`
	Roles     map[string]map[string]json.RawMessage `json:"roles"`
	Needs     map[string][]string                   `json:"needs"`
	Fields    map[string]pourFields                 `json:"fields"`
	Token     string                                `json:"token"`
}

type managedChildAllocator interface {
	AllocateManagedChild(context.Context, string) (string, error)
}

type managedCreate struct {
	Issue  *beads.Issue `json:"issue"`
	Parent string       `json:"parent"`
	Caller string       `json:"caller"`
	Needs  []string     `json:"needs"`
	Pour   bool         `json:"pour"`
	Token  string       `json:"token"`
}

type pourPublication struct {
	Roles   map[string]json.RawMessage `json:"roles"`
	Labels  []string                   `json:"labels"`
	Release string                     `json:"release"`
	Token   string                     `json:"token"`
}

type workPlan struct {
	Item                string                     `json:"item"`
	AddNeed             string                     `json:"addNeed"`
	Reason              *string                    `json:"reason"`
	Session             string                     `json:"session"`
	CheckClosed         bool                       `json:"checkClosed"`
	RepairClosed        bool                       `json:"repairClosed"`
	Edit                bool                       `json:"edit"`
	Claim               bool                       `json:"claim"`
	Fields              map[string]any             `json:"fields"`
	Parent              *string                    `json:"parent"`
	DropNeeds           []string                   `json:"dropNeeds"`
	AttachmentRevisions map[string]string          `json:"attachmentRevisions"`
	Create              *managedCreate             `json:"create"`
	LookupAllocation    string                     `json:"lookupAllocation"`
	AllocationSource    string                     `json:"allocationSource"`
	Publish             *pourPublication           `json:"publish"`
	Hierarchy           *hierarchyEdit             `json:"hierarchy"`
	Metadata            map[string]json.RawMessage `json:"metadata"`
	Choice              *workChoice                `json:"choice"`
	Reopen              []string                   `json:"reopen"`
	ExcludedChildren    []string                   `json:"excludedChildren"`
	ExcludedCallNeeds   []string                   `json:"excludedCallNeeds"`
	LookupPublication   string                     `json:"lookupPublication"`
	CheckWrite          bool                       `json:"checkWrite"`
}

type hierarchyEdit struct {
	Parent     string            `json:"parent"`
	Add        bool              `json:"add"`
	Revisions  map[string]string `json:"revisions"`
	Identities map[string]string `json:"identities"`
}

type workChoice struct {
	Key     string `json:"key"`
	Basis   string `json:"basis"`
	Outcome string `json:"outcome,omitempty"`
	Reopen  bool   `json:"reopen,omitempty"`
}

// gateWait is how long a command waits for a writer gate another process
// holds. Zero refuses at once: a pick or a pour is serialized before it gets
// here, while two messages can arrive at the same moment from two workers.
var gateWait time.Duration

func lock(path string) (*os.File, error) {
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	deadline := time.Now().Add(gateWait)
	for {
		err = syscall.Flock(int(file.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
		if err == nil {
			return file, nil
		}
		if !errors.Is(err, syscall.EWOULDBLOCK) || !time.Now().Before(deadline) {
			file.Close()
			return nil, fmt.Errorf("Beads writer gate unavailable: %w", err)
		}
		time.Sleep(50 * time.Millisecond)
	}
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
	return snapshotWork(ctx, tx, true)
}

func snapshotWork(ctx context.Context, tx beads.Transaction, history bool) (map[string]snapshotItem, error) {
	rows, err := tx.SearchIssues(ctx, "", beads.IssueFilter{
		IncludeDependencies: true,
		SkipCounts:          true,
	})
	if err != nil {
		return nil, err
	}
	items := make(map[string]snapshotItem, len(rows))
	if !history {
		for _, row := range rows {
			items[row.ID] = snapshotItem{Issue: row, Revision: fmt.Sprint(row.RowVersion)}
		}
		verifyRetiredNeeds(ctx, tx, items)
		return items, nil
	}
	evidence, ok := tx.(dependencyEvidenceTransaction)
	if !ok {
		return nil, errors.New("the native store cannot read dependency evidence")
	}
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
	verifyRetiredNeeds(ctx, tx, items)
	return items, nil
}

// A retired ordinary run can leave a reopened caller behind. Only committed
// native history can distinguish that cleanup from deletion of required work.
func verifyRetiredNeeds(ctx context.Context, tx beads.Transaction, items map[string]snapshotItem) {
	ordinary := func(role map[string]any) bool {
		_, picks := role["picks"]
		return !picks && role["choicesInRun"] == nil && role["choice"] == nil && role["whenChoice"] == nil
	}
	candidates := make(map[string]map[string]any)
	live := make(map[string]bool)
	for id, item := range items {
		role, err := adoptionRole(item.Issue)
		if err != nil {
			continue
		}
		if identity, ok := role["issueIdentity"].(string); ok {
			live[identity] = true
		}
		root, _ := role["run"].(string)
		needs, _ := role["pouredNeeds"].(map[string]any)
		if root != "" && items[root].Issue == nil && len(needs) != 0 && ordinary(role) {
			candidates[id] = role
		}
	}
	history, ok := tx.(legacyPourHistory)
	if !ok || len(candidates) == 0 {
		return
	}
	commits, err := history.DotdiwFirstParentHistory(ctx)
	if err != nil || len(commits) == 0 {
		return
	}
	rank := make(map[string]int, len(commits))
	for i, commit := range commits {
		rank[commit] = i
	}
	proved := make(map[string]map[string]any)
	lastClosed := func(id string) map[string]any {
		if role, cached := proved[id]; cached {
			return role
		}
		proved[id] = nil
		if _, err := history.DotdiwLegacyIssueAt(ctx, id, commits[0]); !errors.Is(err, storage.ErrNotFound) {
			return nil
		}
		versions, err := history.DotdiwLegacyHistory(ctx, id)
		if err != nil {
			return nil
		}
		latest := len(commits)
		for _, version := range versions {
			if n, ok := rank[version.CommitHash]; ok && n < latest {
				latest = n
			}
		}
		if latest == len(commits) {
			return nil
		}
		issue, err := history.DotdiwLegacyIssueAt(ctx, id, commits[latest])
		if err != nil || issue.Status != beads.StatusClosed || issue.ClosedAt == nil {
			return nil
		}
		role, err := adoptionRole(issue)
		if err != nil || !ordinary(role) {
			return nil
		}
		identity, _ := role["issueIdentity"].(string)
		if identity == "" {
			return nil
		}
		deleted, err := history.DotdiwAllocationDeleted(ctx, id, identity, "", issue.CreatedAt)
		if err != nil || !deleted {
			return nil
		}
		proved[id] = role
		return role
	}
	for id, role := range candidates {
		root := role["run"].(string)
		identity, _ := role["runIdentity"].(string)
		if identity == "" || live[identity] {
			continue
		}
		owner := lastClosed(root)
		members, _ := owner["pouredMembers"].(map[string]any)
		member, _ := members[id].(string)
		original, _ := role["issueIdentity"].(string)
		if owner["issueIdentity"] != identity || owner["whole"] != true ||
			member == "" || member != original {
			continue
		}
		item := items[id]
		for need, value := range role["pouredNeeds"].(map[string]any) {
			stamp, _ := value.(string)
			if stamp == "" || live[stamp] || items[need].Issue != nil || members[need] != stamp {
				continue
			}
			prerequisite := lastClosed(need)
			if prerequisite["issueIdentity"] == stamp && prerequisite["runIdentity"] == identity {
				item.RetiredNeeds = append(item.RetiredNeeds, need)
			}
		}
		slices.Sort(item.RetiredNeeds)
		items[id] = item
	}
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

type pourFields struct {
	Title       string          `json:"title"`
	Description string          `json:"description"`
	Priority    int             `json:"priority"`
	Type        types.IssueType `json:"issue_type"`
	Status      types.Status    `json:"status"`
}

func (fields pourFields) match(issue *beads.Issue) bool {
	return issue != nil && issue.Title == fields.Title && issue.Description == fields.Description &&
		issue.Priority == fields.Priority && issue.IssueType == fields.Type && issue.Status == fields.Status
}

func hasRole(actual, expected map[string]json.RawMessage) bool {
	if len(actual) != len(expected) {
		return false
	}
	for key, wanted := range expected {
		var stored, declared any
		if json.Unmarshal(wanted, &declared) != nil || json.Unmarshal(actual[key], &stored) != nil ||
			!reflect.DeepEqual(stored, declared) {
			return false
		}
	}
	return true
}

func hasPouredEdges(item snapshotItem, parent string, needs []string) bool {
	want := make(map[string]types.DependencyType, len(needs)+1)
	for _, need := range needs {
		want[need] = types.DepBlocks
	}
	if parent != "" {
		want[parent] = types.DepParentChild
	}
	if len(item.Dependencies) != len(want) {
		return false
	}
	for _, edge := range item.Dependencies {
		if want[edge.DependsOnID] != edge.Type {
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
		len(request.Roles) < 2 || !hasPouredEdges(owner, "", []string{request.Guard}) ||
		!hasPouredEdges(guard, "", nil) {
		return errors.New("could not verify the exact pick run and its guard")
	}
	metadata, rootRole, err := issueMetadata(owner.Issue)
	var published bool
	if err != nil || json.Unmarshal(rootRole["whole"], &published) != nil ||
		published != (guard.Status == beads.StatusClosed) ||
		(published && guard.CloseReason != "poured whole") {
		return errors.New("the guard and pick inventory disagree about activation")
	}
	expectedRoot := request.Roles[request.Owner]
	if published && string(expectedRoot["whole"]) == "false" {
		expectedRoot["whole"] = json.RawMessage("true")
	}
	expectedGuard := request.Fields[request.Guard]
	if published {
		expectedGuard.Status = beads.StatusClosed
	}
	var rootGuard string
	if !request.Fields[request.Owner].match(owner.Issue) || !expectedGuard.match(guard.Issue) ||
		!hasRole(rootRole, expectedRoot) ||
		len(request.Roles[request.Owner]) == 0 || json.Unmarshal(rootRole["guard"], &rootGuard) != nil ||
		rootGuard != request.Guard {
		return errors.New("the pick run no longer has its poured role")
	}
	_, guardRole, err := issueMetadata(guard.Issue)
	var guardKind, guardRun string
	if err != nil || len(request.GuardRole) == 0 || !hasRole(guardRole, request.GuardRole) ||
		json.Unmarshal(guardRole["kind"], &guardKind) != nil || guardKind != "guard" ||
		json.Unmarshal(guardRole["run"], &guardRun) != nil || guardRun != request.Owner {
		return errors.New("could not verify the owning run of the guard")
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
		if verified[key] || !request.Fields[key].match(member.Issue) ||
			!hasPouredEdges(member, owner.ID, request.Needs[key]) || !blocks(member, request.Guard) {
			return fmt.Errorf("could not verify the guarded member %s", key)
		}
		_, role, err := issueMetadata(member.Issue)
		var run string
		if err != nil || len(request.Roles[key]) == 0 || !hasRole(role, request.Roles[key]) ||
			json.Unmarshal(role["run"], &run) != nil || run != request.Owner {
			return fmt.Errorf("could not verify the poured role of %s", key)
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
		if recorded, err := tx.GetMetadata(ctx, "dotdiw-publish-"+request.Token); err != nil || recorded != owner.ID {
			return errors.New("the original activation has no confirmed publication receipt")
		}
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
	if err := closer.CloseIssueChecked(ctx, guard.ID, "poured whole", actor); err != nil {
		return err
	}
	return tx.SetMetadata(ctx, "dotdiw-publish-"+request.Token, owner.ID)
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
	var guard, run, ownerIdentity, targetRunIdentity string
	var whole bool
	if marker := owned["whole"]; marker == nil {
		whole = true
	} else if json.Unmarshal(marker, &whole) != nil {
		return nil, errors.New("could not verify the activated pick inventory")
	}
	_, targetOwned, targetErr := issueMetadata(target.Issue)
	if json.Unmarshal(owned["picks"], &inventory) != nil ||
		json.Unmarshal(owned["picks"], &pickRun) != nil ||
		json.Unmarshal(owned["guard"], &guard) != nil ||
		json.Unmarshal(owned["issueIdentity"], &ownerIdentity) != nil || ownerIdentity == "" ||
		targetErr != nil || json.Unmarshal(targetOwned["run"], &run) != nil ||
		json.Unmarshal(targetOwned["runIdentity"], &targetRunIdentity) != nil || targetRunIdentity != ownerIdentity ||
		pickRun.Identity == "" || pickRun.Identity != decision.Identity || run != decision.Owner ||
		!slices.Contains(pickRun.Picks, pick) || !slices.Contains(pickRun.Members, pick) ||
		items[guard].Issue == nil || items[guard].Status != beads.StatusClosed || !whole {
		return nil, errors.New("could not verify the activated pick inventory")
	}
	_, guardRole, guardErr := issueMetadata(items[guard].Issue)
	var guardRun, guardIdentity, guardKind string
	if named := guardRole["run"]; named != nil && json.Unmarshal(named, &guardRun) != nil {
		return nil, errors.New("could not verify the activated pick guard")
	}
	if guardErr != nil || items[guard].CloseReason != "poured whole" ||
		json.Unmarshal(guardRole["kind"], &guardKind) != nil || guardKind != "guard" ||
		json.Unmarshal(guardRole["runIdentity"], &guardIdentity) != nil || guardIdentity != ownerIdentity ||
		(guardRun != "" && guardRun != decision.Owner) {
		return nil, errors.New("could not verify the activated pick guard")
	}
	var skipped []string
	if outcome == "filter-out" {
		for _, key := range pickRun.Members {
			member := items[key]
			if member.Issue == nil {
				return nil, fmt.Errorf("could not verify member %s", key)
			}
			_, role, err := issueMetadata(member.Issue)
			var run, identity string
			if err != nil || json.Unmarshal(role["run"], &run) != nil || run != decision.Owner ||
				json.Unmarshal(role["runIdentity"], &identity) != nil || identity != ownerIdentity {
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

func enableRelationshipHistory(dir string, store beads.Storage) bool {
	var settings struct {
		Enabled bool  `yaml:"events-journal"`
		Prune   *bool `yaml:"events-journal-auto-prune"`
	}
	data, err := os.ReadFile(filepath.Join(dir, "config.yaml"))
	journal, supported := store.(interface{ SetEventsJournalEnabled(bool) })
	if err != nil || yaml.Unmarshal(data, &settings) != nil || !settings.Enabled ||
		settings.Prune == nil || *settings.Prune || !supported {
		return false
	}
	journal.SetEventsJournalEnabled(true)
	return true
}

func checkWorkspaceWrite(dir string) error {
	if freeze := migration.Find(dir); freeze.Frozen() {
		if freeze.Err != nil {
			return fmt.Errorf("could not verify the migration freeze: %w", freeze.Err)
		}
		return fmt.Errorf("the workspace is frozen for migration at %s", freeze.Path)
	}
	var readonly bool
	if err := config.WithBeadsDir(dir, func() { readonly = config.GetBool("readonly") }); err != nil {
		return fmt.Errorf("could not verify workspace write policy: %w", err)
	}
	if readonly {
		return errors.New("the workspace is read-only")
	}
	return nil
}

func withStore(dir string, requireHistory, allowReadonly bool, run func(context.Context, beads.Storage, selectiveCloser, error) error) error {
	dir, err := filepath.EvalSymlinks(dir)
	if err != nil {
		return err
	}
	data, err := os.ReadFile(filepath.Join(dir, "metadata.json"))
	if err != nil {
		return err
	}
	var cfg configfile.Config
	if json.Unmarshal(data, &cfg) != nil || cfg.DoltMode != configfile.DoltModeEmbedded {
		return errors.New("pick settlement requires the embedded Beads writer")
	}
	restricted := checkWorkspaceWrite(dir)
	if restricted == nil {
		for _, name := range []string{dir + ".gate.lock", filepath.Join(dir, "embeddeddolt.gate.lock")} {
			gate, err := lock(name)
			if err != nil {
				return err
			}
			defer gate.Close()
		}
		restricted = checkWorkspaceWrite(dir)
	}
	ctx := context.Background()
	var store beads.Storage
	if restricted != nil {
		if !allowReadonly {
			return restricted
		}
		store, err = embeddeddolt.OpenReadOnly(ctx, dir, cfg.GetDoltDatabase(), "main")
	} else {
		store, err = beads.OpenBestAvailable(ctx, dir)
	}
	if err != nil {
		return err
	}
	defer store.Close()
	if requireHistory && !enableRelationshipHistory(dir, store) {
		return errors.New("pick settlement requires retained native Beads relationship history")
	}
	closer, supported := store.(selectiveCloser)
	if !supported {
		return errors.New("the native store cannot settle a filtered run")
	}
	return run(ctx, store, closer, restricted)
}

func activateRun(dir, actor string, input io.Reader, output io.Writer) error {
	var request activation
	if err := json.NewDecoder(input).Decode(&request); err != nil {
		return err
	}
	return withStore(dir, true, false, func(ctx context.Context, store beads.Storage, _ selectiveCloser, _ error) error {
		history, ok := store.(interface{ InstallPickRelationshipHistory(context.Context) error })
		if !ok {
			return errors.New("the native store cannot retain dependency evidence")
		}
		if err := history.InstallPickRelationshipHistory(ctx); err != nil {
			return err
		}
		if err := store.RunInTransaction(ctx, "Activate Dotdiw pick run", func(tx beads.Transaction) error {
			if err := checkWorkspaceWrite(dir); err != nil {
				return err
			}
			return activate(ctx, tx, request, actor)
		}); err != nil {
			return err
		}
		return json.NewEncoder(output).Encode("activated")
	})
}

func record(ctx context.Context, store beads.Storage, closer selectiveCloser, dir, actor string, input io.Reader, output io.Writer) error {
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
		if err := checkWorkspaceWrite(dir); err != nil {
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
	if err := checkWorkspaceWrite(dir); err != nil {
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
	if !supported || decision.Session == "" || item.IssueType == "gate" || item.AwaitType != "" {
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
	return closer.CloseIssueExcluding(ctx, item.ID, *decision.Reason, actor, decision.Session, decision.ExcludedChildren, decision.ExcludedCallNeeds)
}

func checkClosedWaits(ctx context.Context, tx beads.Transaction, item snapshotItem) error {
	closer, supported := tx.(checkedTransaction)
	if !supported || item.Status != beads.StatusClosed {
		return errors.New("could not verify the already-closed work")
	}
	blockers, err := closer.ActiveWaitsFor(ctx, item.ID)
	if err != nil || len(blockers) == 0 {
		return err
	}
	return publicops.NewCloseBlockedError(item.ID, blockers)
}

func repairClosedAggregate(ctx context.Context, tx beads.Transaction, actor string, rows map[string]snapshotItem, id string) error {
	item := rows[id]
	_, role, _ := issueMetadata(item.Issue)
	var called string
	_ = json.Unmarshal(role["calls"], &called)
	aggregate := item.IssueType == "molecule" || called != ""
	if !aggregate {
		for _, row := range rows {
			_, member, _ := issueMetadata(row.Issue)
			var run string
			if json.Unmarshal(member["run"], &run) == nil && run == id {
				aggregate = true
				break
			}
		}
	}
	if item.Status != beads.StatusClosed || !aggregate {
		return errors.New("could not verify the closed aggregate to repair")
	}
	return tx.UpdateIssue(ctx, id, map[string]any{"status": "open"}, actor)
}

func editWorkRelationships(ctx context.Context, tx beads.Transaction, actor string, rows map[string]snapshotItem, decision *workPlan) error {
	item := rows[decision.Item]
	if decision.Parent != nil && *decision.Parent != "" {
		parent := rows[*decision.Parent]
		if parent.Issue == nil || parent.ID == item.ID {
			return errors.New("could not verify the proposed parent")
		}
		if _, role, err := issueMetadata(parent.Issue); err == nil && string(role["kind"]) == `"guard"` {
			return errors.New("the proposed parent is a pour guard")
		}
	}
	for _, edge := range item.Dependencies {
		if edge.Type == types.DepParentChild && decision.Parent != nil && edge.DependsOnID != *decision.Parent {
			if err := tx.RemoveDependency(ctx, item.ID, edge.DependsOnID, actor); err != nil {
				return err
			}
		}
		if edge.Type == types.DepBlocks && slices.Contains(decision.DropNeeds, edge.DependsOnID) {
			if err := tx.RemoveDependency(ctx, item.ID, edge.DependsOnID, actor); err != nil {
				return err
			}
		}
	}
	if decision.Parent != nil && *decision.Parent != "" && !parentOf(item, *decision.Parent) {
		return tx.AddDependency(ctx, &beads.Dependency{
			IssueID: item.ID, DependsOnID: *decision.Parent, Type: types.DepParentChild,
		}, actor)
	}
	return nil
}

func writeHierarchy(ctx context.Context, tx beads.Transaction, actor string, rows map[string]snapshotItem, decision *workPlan) error {
	change := decision.Hierarchy
	item, parent := rows[decision.Item], rows[change.Parent]
	if parent.Issue == nil || parent.ID == item.ID {
		return errors.New("could not verify the parent-child endpoints")
	}
	if parentOf(item, parent.ID) == change.Add {
		return nil
	}
	if change.Add {
		for _, edge := range item.Dependencies {
			if edge.Type == types.DepParentChild {
				return errors.New("the child already has a different parent")
			}
		}
		if err := tx.AddDependencyWithOptions(ctx, &beads.Dependency{
			IssueID: item.ID, DependsOnID: parent.ID, Type: types.DepParentChild,
		}, actor, storage.DependencyAddOptions{EmitEvent: true}); err != nil {
			return err
		}
	} else if err := tx.RemoveDependencyWithOptions(ctx, item.ID, parent.ID, actor,
		storage.DependencyRemoveOptions{EmitEvent: true}); err != nil {
		return err
	}
	for id := range change.Revisions {
		if id != item.ID && id != parent.ID {
			return errors.New("the revision is outside the parent-child endpoints")
		}
	}
	for id, identity := range change.Identities {
		row := rows[id]
		if (id != item.ID && id != parent.ID) || row.Issue == nil {
			return errors.New("the identity is outside the parent-child endpoints")
		}
		metadata, err := readIssueMetadata(row.Issue)
		if err != nil {
			return err
		}
		role := make(map[string]json.RawMessage)
		if previous := metadata["dotdiw"]; previous != nil {
			if err := json.Unmarshal(previous, &role); err != nil || role == nil {
				return errors.New("the native edge endpoint has an invalid role")
			}
		}
		if len(role["issueIdentity"]) != 0 {
			return errors.New("the native edge endpoint already has an identity")
		}
		role["issueIdentity"], err = json.Marshal(identity)
		if err != nil {
			return err
		}
		encoded, err := json.Marshal(role)
		if err != nil {
			return err
		}
		if err := writePourRole(ctx, tx, actor, row, encoded); err != nil {
			return err
		}
	}
	if err := writeAttachmentRevisions(ctx, tx, actor, change.Revisions); err != nil {
		return err
	}
	edges, err := tx.GetDependencyRecords(ctx, item.ID)
	if err != nil {
		return err
	}
	item.Dependencies = edges
	if parentOf(item, parent.ID) != change.Add {
		return errors.New("the requested parent-child edge was not confirmed")
	}
	rows[item.ID] = item
	return nil
}

func writeAttachmentRevisions(ctx context.Context, tx beads.Transaction, actor string, revisions map[string]string) error {
	for id, revision := range revisions {
		row, err := tx.GetIssue(ctx, id)
		if err != nil || row == nil {
			return fmt.Errorf("could not confirm the revision target %s", id)
		}
		metadata := make(map[string]json.RawMessage)
		if len(row.Metadata) != 0 && string(row.Metadata) != "null" {
			if err := json.Unmarshal(row.Metadata, &metadata); err != nil {
				return err
			}
		}
		encoded, err := json.Marshal(revision)
		if err != nil {
			return err
		}
		metadata["dotdiw_revision"] = encoded
		merged, err := json.Marshal(metadata)
		if err != nil {
			return err
		}
		if err := tx.UpdateIssue(ctx, id, map[string]any{"metadata": string(merged)}, actor); err != nil {
			return err
		}
	}
	return nil
}

func readIssueMetadata(issue *beads.Issue) (map[string]json.RawMessage, error) {
	metadata := make(map[string]json.RawMessage)
	if len(issue.Metadata) != 0 && string(issue.Metadata) != "null" {
		if err := json.Unmarshal(issue.Metadata, &metadata); err != nil {
			return nil, err
		}
	}
	return metadata, nil
}

func writePourRole(ctx context.Context, tx beads.Transaction, actor string, row snapshotItem, role json.RawMessage) error {
	metadata, err := readIssueMetadata(row.Issue)
	if err != nil {
		return err
	}
	metadata["dotdiw"] = role
	encoded, err := json.Marshal(metadata)
	if err != nil {
		return err
	}
	return tx.UpdateIssue(ctx, row.ID, map[string]any{"metadata": string(encoded)}, actor)
}

func publishPour(ctx context.Context, tx beads.Transaction, actor string, rows map[string]snapshotItem, owner string, publication *pourPublication) error {
	for id, role := range publication.Roles {
		row := rows[id]
		if row.Issue == nil {
			return fmt.Errorf("the poured issue %s is missing", id)
		}
		if err := writePourRole(ctx, tx, actor, row, role); err != nil {
			return err
		}
	}
	for _, id := range publication.Labels {
		if err := tx.AddLabel(ctx, id, "dotdiw-run", actor); err != nil {
			return err
		}
	}
	if publication.Release != "" {
		closer, ok := tx.(checkedTransaction)
		if !ok {
			return errors.New("the native writer cannot release a pour guard")
		}
		if err := closer.CloseIssueChecked(ctx, publication.Release, "poured whole", actor); err != nil {
			return err
		}
	}
	if publication.Token != "" {
		return tx.SetMetadata(ctx, "dotdiw-publish-"+publication.Token, owner)
	}
	return nil
}

func allocationReceipt(ctx context.Context, tx beads.Transaction, token string) (*snapshotItem, error) {
	if token == "" {
		return nil, nil
	}
	receipt, err := tx.GetMetadata(ctx, "dotdiw-create-"+token)
	if err != nil || receipt == "" {
		return nil, err
	}
	var original snapshotItem
	if err := json.Unmarshal([]byte(receipt), &original); err != nil || original.Issue == nil {
		return nil, errors.New("the original allocation receipt could not be verified")
	}
	return &original, nil
}

func liveAllocation(rows map[string]snapshotItem, token, source string) (*snapshotItem, error) {
	var live *snapshotItem
	for _, row := range rows {
		metadata, err := readIssueMetadata(row.Issue)
		if err != nil {
			return nil, err
		}
		var role map[string]json.RawMessage
		var identity, allocation, owner string
		_ = json.Unmarshal(metadata["dotdiw"], &role)
		_ = json.Unmarshal(role["issueIdentity"], &identity)
		_ = json.Unmarshal(metadata["dotdiw_allocation"], &allocation)
		if identity != token && allocation != token {
			continue
		}
		_ = json.Unmarshal(metadata["dotdiw_allocation_source"], &owner)
		if live != nil || identity != token || (source != "" && (owner != source || allocation != token)) {
			return nil, errors.New("the live allocation is ambiguous or belongs to a different source")
		}
		copy := row
		live = &copy
	}
	return live, nil
}

func managedAllocation(ctx context.Context, tx beads.Transaction, rows map[string]snapshotItem, token string) (*snapshotItem, error) {
	original, err := allocationReceipt(ctx, tx, token)
	if err != nil || original == nil {
		return nil, err
	}
	if current := rows[original.ID]; current.Issue != nil {
		_, role, err := issueMetadata(current.Issue)
		var identity string
		if err == nil && json.Unmarshal(role["issueIdentity"], &identity) == nil && identity == token {
			return original, nil
		}
	}
	live, err := liveAllocation(rows, token, "")
	if err != nil {
		return nil, err
	}
	if live == nil {
		return nil, fmt.Errorf("the allocated issue %s is missing or changed identity", original.ID)
	}
	original.ID = live.ID
	return original, nil
}

func createManagedWork(ctx context.Context, tx beads.Transaction, actor string, rows map[string]snapshotItem, decision *workPlan) (*snapshotItem, error) {
	requested := decision.Create
	if allocated, err := managedAllocation(ctx, tx, rows, requested.Token); allocated != nil || err != nil {
		return allocated, err
	}
	issue := requested.Issue
	if issue == nil || issue.ID != "" ||
		(issue.IssueType != types.TypeTask && !(requested.Pour && issue.IssueType == "molecule")) ||
		(issue.Status != types.StatusOpen && !(requested.Pour && issue.Status == types.StatusBlocked)) {
		return nil, errors.New("could not verify the requested creation")
	}
	issue.CreatedBy = actor
	issue.Owner = os.Getenv("GIT_AUTHOR_EMAIL")
	if issue.Owner == "" {
		if email, err := exec.CommandContext(ctx, "git", "config", "user.email").Output(); err == nil {
			issue.Owner = strings.TrimSpace(string(email))
		}
	}
	if err := issue.Validate(); err != nil {
		return nil, err
	}
	if requested.Parent != "" {
		allocator, ok := tx.(managedChildAllocator)
		if !ok || rows[requested.Parent].Issue == nil {
			return nil, errors.New("could not allocate a child of the verified parent")
		}
		var err error
		issue.ID, err = allocator.AllocateManagedChild(ctx, requested.Parent)
		if err != nil {
			return nil, err
		}
	}
	if err := tx.CreateIssue(ctx, issue, actor); err != nil {
		return nil, err
	}
	if requested.Parent != "" {
		if err := tx.AddDependency(ctx, &beads.Dependency{IssueID: issue.ID, DependsOnID: requested.Parent, Type: types.DepParentChild}, actor); err != nil {
			return nil, err
		}
	}
	if requested.Caller != "" {
		if err := tx.AddDependency(ctx, &beads.Dependency{IssueID: requested.Caller, DependsOnID: issue.ID, Type: types.DepBlocks}, actor); err != nil {
			return nil, err
		}
	}
	for _, need := range requested.Needs {
		if rows[need].Issue == nil {
			return nil, fmt.Errorf("the poured prerequisite %s is missing", need)
		}
		if err := tx.AddDependency(ctx, &beads.Dependency{IssueID: issue.ID, DependsOnID: need, Type: types.DepBlocks}, actor); err != nil {
			return nil, err
		}
	}
	if err := writeAttachmentRevisions(ctx, tx, actor, decision.AttachmentRevisions); err != nil {
		return nil, err
	}
	saved, err := tx.GetIssue(ctx, issue.ID)
	if err != nil || saved == nil {
		return nil, errors.New("could not confirm the allocated child")
	}
	saved.Dependencies, err = tx.GetDependencyRecords(ctx, issue.ID)
	if err != nil {
		return nil, err
	}
	original := &snapshotItem{Issue: saved, Revision: fmt.Sprint(saved.RowVersion)}
	if requested.Token != "" {
		receipt, err := json.Marshal(original)
		if err != nil {
			return nil, err
		}
		if err := tx.SetMetadata(ctx, "dotdiw-create-"+requested.Token, string(receipt)); err != nil {
			return nil, err
		}
	}
	return original, nil
}

type migrationAllocation struct {
	Token  string `json:"token"`
	Source string `json:"source"`
	ID     string `json:"id"`
}

func migrationHeldItems(ctx context.Context, tx beads.Transaction, rows map[string]snapshotItem, probes []migrationAllocation) []string {
	var held []string
	tracer, _ := tx.(interface {
		DotdiwAllocationTrace(context.Context, string, string, string, time.Time) (string, bool, error)
	})
	for _, probe := range probes {
		if current, err := liveAllocation(rows, probe.Token, probe.Source); err == nil && current != nil {
			held = append(held, current.ID)
			continue
		}
		original, err := allocationReceipt(ctx, tx, probe.Token)
		if err != nil || original == nil {
			if rows[probe.ID].Issue != nil {
				held = append(held, probe.ID)
			}
			continue
		}
		id := original.ID
		if tracer != nil {
			traced, deleted, traceErr := tracer.DotdiwAllocationTrace(ctx, original.ID, probe.Token, probe.Source, original.CreatedAt)
			if deleted && traceErr == nil {
				continue
			}
			id = traced
		}
		if current := rows[id]; current.Issue != nil && current.CreatedAt.Equal(original.CreatedAt) {
			held = append(held, id)
			continue
		}
		// An unresolved rename may have removed the address as well as the
		// metadata. Only issues compatible with the original allocation are held.
		for key, row := range rows {
			if row.CreatedAt.Equal(original.CreatedAt) {
				_, role, _ := issueMetadata(row.Issue)
				var identity string
				_ = json.Unmarshal(role["issueIdentity"], &identity)
				if identity == "" || identity == probe.Token {
					held = append(held, key)
				}
			}
		}
	}
	return held
}

func work(ctx context.Context, store beads.Storage, dir, actor string, input io.Reader, output io.Writer, history bool, restricted error, probes []migrationAllocation) error {
	dec, enc := json.NewDecoder(input), json.NewEncoder(output)
	var changed *snapshotItem
	var observation map[string]string
	transaction := store.RunInTransaction
	if restricted != nil {
		reader, ok := store.(interface {
			ReadDotdiwWork(context.Context, string, func(beads.Transaction) error) error
		})
		if !ok {
			return restricted
		}
		transaction = reader.ReadDotdiwWork
	}
	err := transaction(ctx, "Record Dotdiw managed work", func(tx beads.Transaction) error {
		reader, supported := tx.(managedReadinessTransaction)
		if !supported {
			return errors.New("the native store cannot verify readiness in a write transaction")
		}
		ready, err := reader.ReadyManagedWork(ctx, beads.WorkFilter{Status: beads.StatusOpen})
		if err != nil {
			return err
		}
		ids := make([]string, 0, len(ready))
		for _, row := range ready {
			ids = append(ids, row.ID)
		}
		if history {
			evidence, supported := tx.(dependencyEvidenceTransaction)
			if !supported {
				return errors.New("the native store cannot read dependency evidence")
			}
			var err error
			history, err = evidence.PickRelationshipHistoryAvailable(ctx)
			if err != nil {
				return err
			}
		}
		rows, err := snapshotWork(ctx, tx, history)
		if err != nil {
			return err
		}
		held := migrationHeldItems(ctx, tx, rows, probes)
		if err := enc.Encode(map[string]any{"protocol": workProtocol, "items": rows, "ready": ids, "history": history, "migrationHeld": held}); err != nil {
			return err
		}
		var decision *workPlan
		if err := dec.Decode(&decision); err != nil || decision == nil {
			return err
		}
		if decision.LookupPublication != "" {
			recorded, err := tx.GetMetadata(ctx, "dotdiw-publish-"+decision.LookupPublication)
			if err != nil {
				return err
			}
			row := rows[decision.Item]
			if recorded != decision.Item || row.Issue == nil {
				return errors.New("the original pour has no confirmed publication receipt")
			}
			if decision.Publish == nil {
				changed = &row
				return nil
			}
		}
		if decision.LookupAllocation != "" {
			if decision.AllocationSource != "" {
				original, err := allocationReceipt(ctx, tx, decision.LookupAllocation)
				if err != nil {
					return err
				}
				if original != nil {
					metadata, _, err := issueMetadata(original.Issue)
					var source string
					if err != nil || json.Unmarshal(metadata["dotdiw_allocation_source"], &source) != nil ||
						source != decision.AllocationSource {
						return errors.New("the original allocation belongs to a different source")
					}
				}
				live, err := liveAllocation(rows, decision.LookupAllocation, decision.AllocationSource)
				if err != nil {
					return err
				}
				if live == nil {
					deletions, ok := tx.(interface {
						DotdiwAllocationDeleted(context.Context, string, string, string, time.Time) (bool, error)
					})
					if !ok || original == nil {
						return errors.New("deletion of the original allocation could not be verified")
					}
					deleted, err := deletions.DotdiwAllocationDeleted(ctx, original.ID, decision.LookupAllocation, decision.AllocationSource, original.CreatedAt)
					if err != nil {
						return err
					}
					if !deleted {
						return errors.New("deletion of the original allocation could not be verified")
					}
					observation = map[string]string{"allocationMissing": "confirmed"}
					return nil
				}
				if original == nil {
					return errors.New("the original allocation receipt is unavailable")
				}
				// Preserve the allocation receipt's fields and use the token's current address.
				original.ID = live.ID
				changed = original
				return nil
			}
			changed, err = managedAllocation(ctx, tx, rows, decision.LookupAllocation)
			if err == nil && changed == nil {
				live, err := liveAllocation(rows, decision.LookupAllocation, "")
				if err != nil {
					return err
				}
				if live != nil {
					return errors.New("the original allocation receipt is unavailable")
				}
				observation = map[string]string{"allocationUnsubmitted": "confirmed"}
			}
			return err
		}
		if restricted != nil {
			return restricted
		}
		if err := checkWorkspaceWrite(dir); err != nil {
			return err
		}
		if decision.CheckWrite {
			observation = map[string]string{"write": "verified"}
			return nil
		}
		if decision.Create != nil {
			changed, err = createManagedWork(ctx, tx, actor, rows, decision)
			return err
		}
		before := rows[decision.Item]
		if decision.AddNeed != "" {
			if before.Issue == nil || rows[decision.AddNeed].Issue == nil {
				return errors.New("the migration dependency endpoints could not be verified")
			}
			if err := tx.AddDependency(ctx, &beads.Dependency{IssueID: decision.Item, DependsOnID: decision.AddNeed, Type: types.DepBlocks}, actor); err != nil {
				return err
			}
			changed = &before
			return nil
		}
		if decision.Publish != nil {
			if before.Issue == nil {
				return errors.New("the poured root is missing")
			}
			if err := publishPour(ctx, tx, actor, rows, decision.Item, decision.Publish); err != nil {
				return err
			}
			row, err := tx.GetIssue(ctx, decision.Item)
			if err != nil {
				return err
			}
			changed = &snapshotItem{Issue: row}
			return nil
		}
		operations := 0
		for _, supplied := range []bool{decision.Reason != nil, decision.CheckClosed, decision.RepairClosed, decision.Edit || len(decision.Fields) != 0, len(decision.Metadata) != 0, decision.Choice != nil, decision.Hierarchy != nil} {
			if supplied {
				operations++
			}
		}
		if before.Issue == nil || operations != 1 {
			return errors.New("could not confirm the exact managed work and its requested operation")
		}
		relationshipEdit := decision.Parent != nil || len(decision.DropNeeds) != 0
		if relationshipEdit {
			if !decision.Edit && len(decision.Fields) == 0 {
				return errors.New("the native store cannot check the proposed work")
			}
			if err := editWorkRelationships(ctx, tx, actor, rows, decision); err != nil {
				return err
			}
			rows, err = snapshotWork(ctx, tx, history)
			if err != nil {
				return err
			}
			before = rows[decision.Item]
			prospective, err := reader.ReadyManagedWork(ctx, beads.WorkFilter{Status: beads.StatusOpen})
			if err != nil {
				return err
			}
			ids = make([]string, 0, len(prospective))
			for _, row := range prospective {
				ids = append(ids, row.ID)
			}
			if err := enc.Encode(map[string]any{"items": rows, "ready": ids}); err != nil {
				return err
			}
			var authorized bool
			if err := dec.Decode(&authorized); err != nil {
				return err
			}
			if !authorized {
				return errWorkNotAuthorized
			}
			if err := writeAttachmentRevisions(ctx, tx, actor, decision.AttachmentRevisions); err != nil {
				return err
			}
		}
		if decision.Hierarchy != nil {
			if err := writeHierarchy(ctx, tx, actor, rows, decision); err != nil {
				return err
			}
			before = rows[decision.Item]
		} else if decision.Choice != nil {
			if err := writeChoice(ctx, tx, actor, rows, decision); err != nil {
				return err
			}
		} else if decision.Reason != nil {
			if err := closeWork(ctx, tx, actor, rows, decision); err != nil {
				return err
			}
		} else if decision.CheckClosed {
			if err := checkClosedWaits(ctx, tx, before); err != nil {
				return err
			}
		} else if decision.RepairClosed {
			if err := repairClosedAggregate(ctx, tx, actor, rows, decision.Item); err != nil {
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
			if !decision.Edit && before.Status != beads.StatusInProgress && !slices.Contains(ids, decision.Item) {
				return errors.New("the Beads work is no longer ready")
			}
			for field := range decision.Fields {
				if !slices.Contains([]string{"status", "assignee", "title", "priority"}, field) {
					return fmt.Errorf("unsupported managed field %s", field)
				}
			}
			if decision.Claim {
				claimer, ok := tx.(managedClaimTransaction)
				if !ok {
					return errors.New("the native writer cannot claim work in this transaction")
				}
				if err := claimer.ClaimManagedWork(ctx, decision.Item, actor); err != nil {
					return err
				}
				delete(decision.Fields, "assignee")
				delete(decision.Fields, "status")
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
			if status, ok := decision.Fields["status"].(string); ok && before.Status == beads.StatusClosed && status != "closed" {
				decision.Fields["close_reason"] = ""
			}
			if len(decision.Fields) != 0 {
				if err := tx.UpdateIssue(ctx, decision.Item, decision.Fields, actor); err != nil {
					return err
				}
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
		before.Issue = row
		before.Revision = fmt.Sprint(row.RowVersion)
		changed = &before
		return nil
	})
	if errors.Is(err, errWorkNotAuthorized) {
		return nil
	}
	var blocked *publicops.BlockedError
	if errors.As(err, &blocked) {
		ids := make([]string, 0, len(blocked.Blockers))
		for _, blocker := range blocked.Blockers {
			ids = append(ids, blocker.ID)
		}
		return enc.Encode(map[string]any{"id": blocked.IssueID, "blockedBy": ids})
	}
	if err == nil && observation != nil {
		return enc.Encode(observation)
	}
	if err != nil || changed == nil {
		return err
	}
	return enc.Encode(changed)
}

func retirePour(dir, attempt string) (string, error) {
	decoded, err := hex.DecodeString(attempt)
	if err != nil || len(decoded) != 16 || hex.EncodeToString(decoded) != attempt {
		return "", errors.New("give the pour attempt ID from its receipt")
	}
	directory, err := os.Open(dir)
	if err != nil {
		return "", err
	}
	defer directory.Close()
	if err := syscall.Flock(int(directory.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return "", fmt.Errorf("could not lock the pour journal: %w", err)
	}
	entries, err := filepath.Glob(filepath.Join(dir, "dotdiw-pour-*.json"))
	if err != nil {
		return "", err
	}
	for _, entry := range entries {
		data, err := os.ReadFile(entry)
		if err != nil {
			return "", err
		}
		var saved struct {
			Identity    string            `json:"identity"`
			Correlation *string           `json:"correlation"`
			Retired     bool              `json:"retired"`
			Guard       string            `json:"guard"`
			Steps       map[string]string `json:"steps"`
			Allocations map[string]string `json:"allocations"`
			Publication struct {
				Publication pourPublication            `json:"publication"`
				Roles       map[string]json.RawMessage `json:"roles"`
			} `json:"publication"`
			Final struct {
				Publication pourPublication `json:"publication"`
			} `json:"final"`
		}
		if err := json.Unmarshal(data, &saved); err != nil {
			return "", err
		}
		if saved.Retired || (saved.Identity != attempt && saved.Publication.Publication.Token != attempt) {
			continue
		}
		token := saved.Final.Publication.Token
		if token == "" {
			token = attempt
		}
		allocations := saved.Allocations
		if allocations == nil {
			allocations = make(map[string]string)
		}
		reserved := []string{attempt, saved.Guard}
		for _, identity := range saved.Steps {
			reserved = append(reserved, identity)
		}
		for key, encoded := range saved.Publication.Roles {
			var role struct {
				Identity string `json:"issueIdentity"`
			}
			if err := json.Unmarshal(encoded, &role); err != nil || role.Identity == "" {
				return "", fmt.Errorf("the publication receipt for %s has no identity", key)
			}
			allocations[role.Identity] = key
		}
		published := ""
		missing := []string{}
		if err := withStore(dir, false, false, func(ctx context.Context, store beads.Storage, _ selectiveCloser, _ error) error {
			return store.RunInTransaction(ctx, "Recover Dotdiw pour receipts", func(tx beads.Transaction) error {
				var err error
				published, err = tx.GetMetadata(ctx, "dotdiw-publish-"+token)
				if err != nil {
					return err
				}
				for _, identity := range reserved {
					if identity == "" {
						continue
					}
					raw, err := tx.GetMetadata(ctx, "dotdiw-create-"+identity)
					if err != nil {
						return err
					}
					if raw == "" {
						continue
					}
					var original snapshotItem
					if err := json.Unmarshal([]byte(raw), &original); err != nil || original.Issue == nil {
						return fmt.Errorf("could not recover the native allocation for %s", identity)
					}
					allocations[identity] = original.ID
				}
				rows, err := snapshotWork(ctx, tx, false)
				if err != nil {
					return err
				}
				for identity, key := range allocations {
					row := rows[key]
					if row.Issue == nil {
						missing = append(missing, key)
						continue
					}
					role, err := adoptionRole(row.Issue)
					if err != nil || role["issueIdentity"] != identity {
						missing = append(missing, key)
					}
				}
				if published != "" && len(missing) == 0 {
					return fmt.Errorf("the published pour %s still has all of its allocated issues", published)
				}
				return nil
			})
		}); err != nil {
			return "", err
		}
		var receipt map[string]json.RawMessage
		if err := json.Unmarshal(data, &receipt); err != nil {
			return "", err
		}
		receipt["retired"] = json.RawMessage("true")
		slices.Sort(missing)
		receipt["allocations"], _ = json.Marshal(allocations)
		receipt["publishedRoot"], _ = json.Marshal(published)
		receipt["missingIssues"], _ = json.Marshal(missing)
		archive := filepath.Join(dir, "dotdiw-retired-pour-"+attempt+".json")
		if err := writeRetirement(dir, archive, receipt); err != nil {
			return "", err
		}
		if saved.Correlation != nil {
			err = writeRetirement(dir, entry, receipt)
		} else {
			err = os.Remove(entry)
		}
		if err != nil {
			return "", err
		}
		return archive, directory.Sync()
	}
	return "", errors.New("no active pour matched that attempt ID")
}

func writeRetirement(dir, path string, receipt map[string]json.RawMessage) error {
	file, err := os.CreateTemp(dir, "dotdiw-retirement-")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	defer file.Close()
	if err := json.NewEncoder(file).Encode(receipt); err != nil {
		return err
	}
	if err := file.Sync(); err != nil {
		return err
	}
	if err := file.Close(); err != nil {
		return err
	}
	return os.Rename(file.Name(), path)
}

type legacyPourHistory interface {
	DotdiwFirstParentHistory(context.Context) ([]string, error)
	DotdiwAllocationDeleted(context.Context, string, string, string, time.Time) (bool, error)
	DotdiwLegacyHistory(context.Context, string) ([]*storage.HistoryEntry, error)
	DotdiwLegacyIssueAt(context.Context, string, string) (*types.Issue, error)
	DotdiwLegacyMembersAt(context.Context, string, string) ([]string, error)
	DotdiwLegacyNeedsAt(context.Context, string, []string) (map[string]map[string]bool, error)
	DotdiwLegacyMemberNeedsAt(context.Context, string, string) ([]string, error)
	DotdiwLegacyFlatMembers(context.Context, string, time.Time) ([]string, error)
	DotdiwLegacyIntroductions(context.Context, []string) (map[string][]string, error)
	DotdiwLegacyFlatMemberAtIntroduction(context.Context, string, string, string) (bool, error)
	DotdiwLegacyAttachedAt(context.Context, string, string, string) (bool, error)
	DotdiwLegacyDeletedAttachment(context.Context, string, string, string) (bool, error)
}

type legacyMember struct {
	Caller string   `json:"caller"`
	Needs  []string `json:"needs"`
}

func originalGuardRelease(ctx context.Context, history legacyPourHistory, guard *types.Issue) (*storage.HistoryEntry, error) {
	entries, err := history.DotdiwLegacyHistory(ctx, guard.ID)
	if err != nil {
		return nil, err
	}
	if len(entries) == 0 {
		return nil, fmt.Errorf("cannot verify the original release of guard %s", guard.ID)
	}
	first := entries[len(entries)-1].Issue
	if !first.CreatedAt.Equal(guard.CreatedAt) || !first.UpdatedAt.Equal(first.CreatedAt) ||
		first.Status == types.StatusClosed {
		return nil, fmt.Errorf("cannot verify the original creation of guard %s", guard.ID)
	}
	for i := len(entries) - 2; i >= 0; i-- {
		entry := entries[i]
		if !entry.Issue.CreatedAt.Equal(guard.CreatedAt) {
			break
		}
		if entry.Issue.Status == types.StatusClosed && entry.Issue.ClosedAt != nil &&
			entry.Issue.CloseReason == "poured whole" {
			return entry, nil
		}
	}
	return nil, fmt.Errorf("cannot verify the original release of guard %s", guard.ID)
}

func verifyAdoptedInventory(rows map[string]snapshotItem, root string, members map[string][]string, rootRole map[string]any) error {
	published, _ := rootRole["pouredMembers"].(map[string]any)
	bindings, _ := rootRole["pouredRoles"].(map[string]any)
	runIdentity, _ := rootRole["issueIdentity"].(string)
	if runIdentity == "" {
		return fmt.Errorf("cannot verify the adopted run %s", root)
	}
	data, err := json.Marshal(rootRole["adoptedInventory"])
	if err != nil {
		return err
	}
	var original map[string]legacyMember
	if err := json.Unmarshal(data, &original); err != nil {
		return err
	}
	if len(original) != len(members) || len(published) != len(members) {
		return errors.New("the receipt must match the verified original inventory")
	}
	children := make(map[string][]string)
	for child, member := range original {
		if member.Caller != "" {
			children[member.Caller] = append(children[member.Caller], child)
		}
	}
	for id, needs := range members {
		graph, exists := original[id]
		if !exists || rows[id].Issue == nil {
			return fmt.Errorf("cannot verify original member %s", id)
		}
		role, err := adoptionRole(rows[id].Issue)
		caller, _ := role["within"].(string)
		binding, _ := bindings[id].(map[string]any)
		step, _ := binding["step"].(string)
		actualNeeds, _ := role["pouredNeeds"].(map[string]any)
		identity, _ := published[id].(string)
		if err != nil || identity == "" || role["issueIdentity"] != identity ||
			role["run"] != root || role["runIdentity"] != runIdentity || step == "" ||
			role["step"] != step || !reflect.DeepEqual(role["within"], binding["within"]) ||
			!reflect.DeepEqual(role["calls"], binding["calls"]) ||
			caller != graph.Caller || (caller != "" && !reflect.DeepEqual(role["withinIdentity"], published[caller])) ||
			len(actualNeeds) != len(graph.Needs) {
			return fmt.Errorf("%s no longer matches its verified original role", id)
		}
		for _, need := range graph.Needs {
			expected, _ := published[need].(string)
			if expected == "" || actualNeeds[need] != expected {
				return fmt.Errorf("%s no longer records its original requirement %s", id, need)
			}
		}
		proposed := slices.Clone(needs)
		listed := make(map[string]bool, len(proposed))
		for _, need := range proposed {
			listed[need] = true
		}
		for _, child := range children[id] {
			if !listed[child] {
				proposed = append(proposed, child)
			}
		}
		slices.Sort(proposed)
		if needs == nil || !slices.Equal(proposed, graph.Needs) {
			return fmt.Errorf("the receipt changes the verified requirements of %s", id)
		}
	}
	return nil
}

func legacyFlatWitness(dir string, root *types.Issue, members []string) error {
	file, err := os.Open(filepath.Join(filepath.Dir(dir), "witness.jsonl"))
	if err != nil {
		return fmt.Errorf("run %s needs its original flat pour witness (witness.jsonl): %w", root.ID, err)
	}
	defer file.Close()
	scanner := bufio.NewScanner(file)
	scanner.Buffer(make([]byte, 4096), 8*1024*1024)
	found := false
	expected := slices.Clone(members)
	slices.Sort(expected)
	for scanner.Scan() {
		var event struct {
			Label    string    `json:"label"`
			Source   string    `json:"source"`
			Tracker  string    `json:"tracker"`
			Molecule string    `json:"moleculeId"`
			Steps    []string  `json:"stepIds"`
			Time     time.Time `json:"occurredAt"`
		}
		if json.Unmarshal(scanner.Bytes(), &event) != nil || event.Label != "procedure_poured" ||
			event.Source != "dotdiwInvocations" || event.Molecule != root.ID ||
			event.Tracker != "" && event.Tracker != "beads" || event.Time.Add(time.Second).Before(root.CreatedAt) {
			continue
		}
		slices.Sort(event.Steps)
		if !slices.Equal(event.Steps, expected) {
			for _, id := range event.Steps {
				if !slices.Contains(expected, id) {
					return fmt.Errorf("original witnessed member %s is absent from the inventory supplied", id)
				}
			}
			for _, id := range expected {
				if !slices.Contains(event.Steps, id) {
					return fmt.Errorf("%s is absent from the original pour witness", id)
				}
			}
			return fmt.Errorf("the original pour witness of %s is ambiguous", root.ID)
		}
		found = true
	}
	if err := scanner.Err(); err != nil {
		return err
	}
	if !found {
		return fmt.Errorf("run %s needs its original flat pour witness (witness.jsonl)", root.ID)
	}
	return nil
}

func verifyLegacyFlatBoundary(ctx context.Context, history legacyPourHistory, dir string, root *types.Issue, commit string, members []string, later []string, originalNeeds map[string]map[string]bool, introductions map[string][]string) error {
	if err := legacyFlatWitness(dir, root, members); err != nil {
		return err
	}
	versions, err := history.DotdiwLegacyHistory(ctx, root.ID)
	if err != nil {
		return err
	}
	if len(versions) == 0 {
		return fmt.Errorf("cannot verify the original publication of %s", root.ID)
	}
	for _, version := range versions {
		if !version.Issue.CreatedAt.Equal(root.CreatedAt) {
			return fmt.Errorf("historical key %s has held more than one run", root.ID)
		}
	}
	historical, err := history.DotdiwLegacyFlatMembers(ctx, root.ID, root.CreatedAt)
	if err != nil {
		return err
	}
	if len(introductions[root.ID]) != 1 {
		return fmt.Errorf("cannot verify the original introduction of run %s", root.ID)
	}
	commits, err := history.DotdiwFirstParentHistory(ctx)
	if err != nil {
		return err
	}
	position := make(map[string]int, len(commits))
	for at, revision := range commits {
		position[revision] = at
	}
	boundary, published := position[commit]
	rootAt, rooted := position[introductions[root.ID][0]]
	if !published || !rooted || boundary >= rootAt {
		return fmt.Errorf("cannot verify the original publication boundary of %s", root.ID)
	}
	original := make(map[string]bool, len(members))
	for _, id := range members {
		original[id] = true
	}
	births := make(map[string]bool, len(members))
	for _, id := range members {
		born := introductions[id]
		if len(born) != 1 {
			return fmt.Errorf("cannot verify the original introduction of %s", id)
		}
		poured, err := history.DotdiwLegacyFlatMemberAtIntroduction(ctx, id, root.ID, born[0])
		if err != nil {
			return err
		}
		if !poured {
			return fmt.Errorf("%s was not introduced as an original member of %s", id, root.ID)
		}
		at, known := position[born[0]]
		if !known || at < boundary || at >= rootAt {
			return fmt.Errorf("cannot verify the original publication of %s", id)
		}
		births[born[0]] = true
		needs, err := history.DotdiwLegacyMemberNeedsAt(ctx, id, born[0])
		if err != nil {
			return err
		}
		initial := make(map[string]bool)
		for _, target := range needs {
			if original[target] {
				initial[target] = true
			}
		}
		if !maps.Equal(initial, originalNeeds[id]) {
			return fmt.Errorf("the archived requirements of %s differ from its original creation", id)
		}
	}
	attachments := make(map[string]bool, len(later))
	for _, id := range later {
		attachments[id] = true
	}
	for _, id := range historical {
		if original[id] {
			continue
		}
		if attachments[id] {
			// The item may have existed independently at publication. Its
			// historical membership and its creation are separate observations.
			attached, err := history.DotdiwLegacyAttachedAt(ctx, id, root.ID, commit)
			if err != nil {
				return err
			}
			if !attached {
				continue
			}
			return fmt.Errorf("cannot verify that %s was attached after publication", id)
		}
		return fmt.Errorf("historical member %s is absent from the original inventory supplied", id)
	}
	if !births[commit] {
		return fmt.Errorf("the supplied commit does not record the final witnessed member of %s", root.ID)
	}
	return nil
}

// adoptInventory checks the operator's original receipt against every surviving member.
func adoptInventory(dir, actor string, input io.Reader) error {
	var receipt struct {
		Root              string              `json:"root"`
		Members           map[string][]string `json:"members"`
		Later             []string            `json:"later"`
		PublicationCommit string              `json:"publicationCommit"`
	}
	if err := json.NewDecoder(input).Decode(&receipt); err != nil {
		return err
	}
	return withStore(dir, false, false, func(ctx context.Context, store beads.Storage, _ selectiveCloser, _ error) error {
		return store.RunInTransaction(ctx, "Verify original Dotdiw inventory", func(tx beads.Transaction) error {
			if err := checkWorkspaceWrite(dir); err != nil {
				return err
			}
			rows, err := snapshotWork(ctx, tx, false)
			if err != nil {
				return err
			}
			root := rows[receipt.Root]
			if root.Issue == nil || root.IssueType != "molecule" || len(receipt.Members) == 0 {
				return errors.New("give the original run and its complete original member map")
			}
			rootRole, err := adoptionRole(root.Issue)
			if err != nil {
				return err
			}
			for _, key := range []string{"pouredPlan", "picks"} {
				if rootRole[key] != nil {
					return errors.New("inventory recovery requires a legacy run without picks")
				}
			}
			if rootRole["pouredMembers"] != nil && rootRole["adoptedProof"] == "birth-v1" && rootRole["adoptedPublication"] != nil {
				return verifyAdoptedInventory(rows, root.ID, receipt.Members, rootRole)
			}
			repairUnverified := rootRole["pouredMembers"] != nil
			history, ok := tx.(legacyPourHistory)
			if !ok {
				return errors.New("the native publication history is unavailable")
			}
			guardID, _ := rootRole["guard"].(string)
			var guardRole map[string]any
			var releasedAt *time.Time
			commit := receipt.PublicationCommit
			if commit == "" {
				commit, _ = rootRole["adoptedPublication"].(string)
			}
			if guardID != "" {
				guard := rows[guardID]
				if guard.Issue == nil || guard.Status != types.StatusClosed || guard.ClosedAt == nil ||
					guard.CloseReason != "poured whole" || !blocks(root, guardID) {
					return fmt.Errorf("cannot verify the released original guard %s", guardID)
				}
				guardRole, err = adoptionRole(guard.Issue)
				if err != nil || guardRole["kind"] != "guard" || guardRole["run"] != root.ID {
					return fmt.Errorf("cannot verify the released original guard %s", guardID)
				}
				release, err := originalGuardRelease(ctx, history, guard.Issue)
				if err != nil {
					return err
				}
				releasedAt, commit = release.Issue.ClosedAt, release.CommitHash
			}
			if len(commit) != 32 || strings.IndexFunc(commit, func(r rune) bool {
				return !strings.ContainsRune("0123456789abcdefghijklmnopqrstuv", r)
			}) >= 0 {
				member := slices.Sorted(maps.Keys(receipt.Members))[0]
				return fmt.Errorf("an archived publication commit is needed to verify original member %s in %s", member, root.ID)
			}
			originalRoot, err := history.DotdiwLegacyIssueAt(ctx, root.ID, commit)
			if err != nil || !originalRoot.CreatedAt.Equal(root.CreatedAt) || originalRoot.IssueType != root.IssueType {
				return fmt.Errorf("cannot verify the original run %s at publication", root.ID)
			}
			originalIDs, err := history.DotdiwLegacyMembersAt(ctx, root.ID, commit)
			if err != nil {
				return err
			}
			for _, member := range originalIDs {
				if _, present := receipt.Members[member]; !present {
					return fmt.Errorf("original member %s is absent from the inventory supplied", member)
				}
			}
			if len(originalIDs) != len(receipt.Members) {
				return fmt.Errorf("the supplied inventory does not match the original members of %s", root.ID)
			}
			originalNeeds, err := history.DotdiwLegacyNeedsAt(ctx, commit, originalIDs)
			if err != nil {
				return err
			}
			introductions, err := history.DotdiwLegacyIntroductions(ctx, append([]string{root.ID}, originalIDs...))
			if err != nil {
				return err
			}
			if guardID == "" {
				if err := verifyLegacyFlatBoundary(ctx, history, dir, root.Issue, commit, originalIDs, receipt.Later, originalNeeds, introductions); err != nil {
					return err
				}
			}
			keys := make(map[string]string)
			roles := make(map[string]map[string]any)
			type stepScope struct{ caller, step string }
			steps := make(map[stepScope]bool)
			for id, needs := range receipt.Members {
				member := rows[id]
				if member.Issue == nil || member.IssueType != types.TypeTask || member.CreatedAt.Before(root.CreatedAt) {
					return fmt.Errorf("cannot verify original member %s", id)
				}
				if releasedAt != nil && member.CreatedAt.After(*releasedAt) {
					return fmt.Errorf("original member %s was created after the guard was released", id)
				}
				role, err := adoptionRole(member.Issue)
				if err != nil || role["run"] != root.ID || role["picks"] != nil {
					return fmt.Errorf("cannot verify the original role of %s", id)
				}
				original, err := history.DotdiwLegacyIssueAt(ctx, id, commit)
				if err != nil || !original.CreatedAt.Equal(member.CreatedAt) || original.IssueType != member.IssueType {
					return fmt.Errorf("%s does not match its original incarnation at publication", id)
				}
				if guardID == "" {
					versions, err := history.DotdiwLegacyHistory(ctx, id)
					if err != nil {
						return err
					}
					for _, version := range versions {
						if !version.Issue.CreatedAt.Equal(original.CreatedAt) {
							return fmt.Errorf("historical key %s has held more than one member", id)
						}
					}
				}
				historicalRole, err := adoptionRole(original)
				if err != nil {
					return fmt.Errorf("%s does not match its original role at publication", id)
				}
				births := introductions[id]
				if len(births) != 1 {
					return fmt.Errorf("cannot verify the original introduction of %s", id)
				}
				birth, err := history.DotdiwLegacyIssueAt(ctx, id, births[0])
				if err != nil {
					return err
				}
				createdRole, err := adoptionRole(birth)
				if err != nil {
					return fmt.Errorf("cannot verify the authored role of %s at creation", id)
				}
				for _, field := range []string{"run", "step", "within", "calls"} {
					before, beforeSet := historicalRole[field].(string)
					initial, initialSet := createdRole[field].(string)
					if initial != before || initialSet != beforeSet {
						return fmt.Errorf("%s changed its original %s before publication", id, field)
					}
					now, nowSet := role[field].(string)
					if before != now || beforeSet != nowSet {
						return fmt.Errorf("%s does not match its original %s at publication", id, field)
					}
				}
				caller, _ := role["within"].(string)
				step, ok := role["step"].(string)
				scope := stepScope{caller, step}
				if !ok || step == "" || steps[scope] || needs == nil || (role["within"] != nil && caller == "") {
					return fmt.Errorf("%s needs a unique original step in its call and a dependency list", id)
				}
				steps[scope] = true
				keys[id] = adoptionIdentity(role)
				roles[id] = role
			}
			graph := make(map[string]legacyMember, len(roles))
			bindings := make(map[string]map[string]any, len(roles))
			for id, role := range roles {
				if caller, _ := role["within"].(string); caller != "" {
					called, _ := roles[caller]["calls"].(string)
					if guardID == "" || caller == id || called == "" || !blocks(rows[caller], id) {
						return fmt.Errorf("cannot verify the original call %s for %s", caller, id)
					}
					if token := role["withinIdentity"]; token != nil && token != keys[caller] {
						return fmt.Errorf("%s names a different original caller", id)
					}
					role["withinIdentity"] = keys[caller]
					if !slices.Contains(receipt.Members[caller], id) {
						receipt.Members[caller] = append(receipt.Members[caller], id)
					}
				}
			}
			for id, needs := range receipt.Members {
				member := rows[id]
				expected := make(map[string]bool)
				parents := 0
				for _, need := range needs {
					if !originalNeeds[id][need] || expected[need] || !blocks(member, need) {
						return fmt.Errorf("cannot verify original requirement %s for %s", need, id)
					}
					expected[need] = true
				}
				for need := range originalNeeds[id] {
					if !expected[need] {
						return fmt.Errorf("the receipt omits original requirement %s for %s", need, id)
					}
				}
				for _, edge := range member.Dependencies {
					if edge.Type == types.DepBlocks {
						if _, inRun := receipt.Members[edge.DependsOnID]; inRun && !expected[edge.DependsOnID] {
							return fmt.Errorf("%s has an unexpected run requirement %s", id, edge.DependsOnID)
						}
					} else if edge.Type == types.DepParentChild {
						parents++
					}
				}
				if parents > 1 {
					return fmt.Errorf("%s has ambiguous native parents", id)
				}
			}
			identity := adoptionIdentity(rootRole)
			later := make(map[string]bool, len(receipt.Later))
			for _, id := range receipt.Later {
				row := rows[id]
				if keys[id] != "" || id == guardID {
					return fmt.Errorf("cannot verify later attachment %s", id)
				}
				if row.Issue == nil {
					deleted, err := history.DotdiwLegacyDeletedAttachment(ctx, id, root.ID, commit)
					if err != nil {
						return err
					}
					if !deleted {
						return fmt.Errorf("cannot verify deleted later attachment %s", id)
					}
					continue
				}
				role, err := adoptionRole(row.Issue)
				if err != nil || role["run"] != root.ID {
					return fmt.Errorf("later attachment %s does not identify this run", id)
				}
				later[id] = true
			}
			for id, row := range rows {
				role, err := adoptionRole(row.Issue)
				if err != nil || role["run"] != root.ID || keys[id] != "" || id == guardID {
					continue
				}
				if role["calls"] != nil || role["picks"] != nil || role["choice"] != nil || role["whenChoice"] != nil ||
					(role["step"] != nil && !later[id] && (releasedAt == nil || !row.CreatedAt.After(*releasedAt))) {
					return fmt.Errorf("original member %s is absent from the inventory supplied", id)
				}
				// Later ordinary attachments still participate in the live graph.
				// They supply neither original membership nor original prerequisite evidence.
				if current := role["runIdentity"]; current != nil && current != identity {
					return fmt.Errorf("later attachment %s names a different run", id)
				}
				caller, _ := role["within"].(string)
				if role["within"] != nil {
					called, _ := roles[caller]["calls"].(string)
					if called == "" || !blocks(rows[caller], id) {
						return fmt.Errorf("cannot verify the caller of later attachment %s", id)
					}
					if expected := role["withinIdentity"]; expected != nil && expected != keys[caller] {
						return fmt.Errorf("later attachment %s names a different caller", id)
					}
					role["withinIdentity"] = keys[caller]
				} else if role["runIdentity"] != identity && !adoptionHasParent(rows, id, root.ID, keys) {
					return fmt.Errorf("cannot verify the relationship of later attachment %s", id)
				}
				adoptionIdentity(role)
				if repairUnverified {
					delete(role, "pouredNeeds")
				}
				role["runIdentity"] = identity
				encoded, err := json.Marshal(role)
				if err != nil {
					return err
				}
				if err := writePourRole(ctx, tx, actor, row, encoded); err != nil {
					return err
				}
			}
			for id, role := range roles {
				if token := role["runIdentity"]; token != nil && token != identity {
					return fmt.Errorf("%s names a different original run", id)
				}
				needs := make(map[string]string)
				for _, need := range receipt.Members[id] {
					needs[need] = keys[need]
				}
				caller, _ := role["within"].(string)
				orderedNeeds := slices.Clone(receipt.Members[id])
				slices.Sort(orderedNeeds)
				graph[id] = legacyMember{Caller: caller, Needs: orderedNeeds}
				binding := make(map[string]any)
				for _, field := range []string{"step", "within", "calls"} {
					if value := role[field]; value != nil {
						binding[field] = value
					}
				}
				bindings[id] = binding
				role["runIdentity"], role["pouredNeeds"] = identity, needs
				encoded, err := json.Marshal(role)
				if err != nil {
					return err
				}
				if err := writePourRole(ctx, tx, actor, rows[id], encoded); err != nil {
					return err
				}
			}
			if guardRole != nil {
				adoptionIdentity(guardRole)
				guardRole["runIdentity"] = identity
				encoded, err := json.Marshal(guardRole)
				if err != nil {
					return err
				}
				if err := writePourRole(ctx, tx, actor, rows[guardID], encoded); err != nil {
					return err
				}
			}
			rootRole["pouredMembers"], rootRole["pouredRoles"], rootRole["adoptedInventory"], rootRole["whole"] = keys, bindings, graph, true
			rootRole["adoptedPublication"], rootRole["adoptedProof"] = commit, "birth-v1"
			encoded, err := json.Marshal(rootRole)
			if err != nil {
				return err
			}
			return writePourRole(ctx, tx, actor, root, encoded)
		})
	})
}

func adoptionHasParent(rows map[string]snapshotItem, id, root string, originals map[string]string) bool {
	seen := make(map[string]bool)
	for id != "" && !seen[id] {
		seen[id] = true
		row := rows[id]
		if row.Issue == nil {
			return false
		}
		parent := ""
		for _, edge := range row.Dependencies {
			if edge.Type != types.DepParentChild {
				continue
			}
			if parent != "" {
				return false
			}
			parent = edge.DependsOnID
		}
		if parent == root || originals[parent] != "" {
			return true
		}
		id = parent
	}
	return false
}

func adoptionRole(issue *beads.Issue) (map[string]any, error) {
	metadata, err := readIssueMetadata(issue)
	if err != nil {
		return nil, err
	}
	role := make(map[string]any)
	if raw := metadata["dotdiw"]; raw != nil {
		if err := json.Unmarshal(raw, &role); err != nil || role == nil {
			return nil, errors.New("could not read the original Dotdiw role")
		}
	}
	return role, nil
}

func adoptionIdentity(role map[string]any) string {
	if id, ok := role["issueIdentity"].(string); ok {
		if bytes, err := hex.DecodeString(id); err == nil && len(bytes) == 16 && strings.ToLower(id) == id {
			return id
		}
	}
	var token [16]byte
	rand.Read(token[:])
	id := hex.EncodeToString(token[:])
	role["issueIdentity"] = id
	return id
}

type migrationClaim struct {
	Label string `json:"label"`
	Text  string `json:"text"`
}

func verifyMigrationClaims(issue *beads.Issue, labels []string, expected []migrationClaim) error {
	metadata, err := readIssueMetadata(issue)
	if err != nil {
		return err
	}
	type storedClaim struct {
		migrationClaim
		First int64 `json:"first"`
	}
	actual := make([]storedClaim, 0, len(expected))
	for _, label := range labels {
		key := "dotdiw_value." + strings.ReplaceAll(label, "-", "_")
		if raw := metadata[key]; len(raw) != 0 && string(raw) != "null" {
			var encoded string
			if json.Unmarshal(raw, &encoded) == nil {
				raw = json.RawMessage(encoded)
			}
			entry := storedClaim{migrationClaim: migrationClaim{Label: label}}
			if err := json.Unmarshal(raw, &entry); err != nil {
				return fmt.Errorf("cannot verify migrated value %s on %s", label, issue.ID)
			}
			if entry.Text != "" {
				actual = append(actual, entry)
			}
		}
	}
	slices.SortFunc(actual, func(a, b storedClaim) int {
		if a.First < b.First {
			return -1
		}
		if a.First > b.First {
			return 1
		}
		return strings.Compare(a.Label, b.Label)
	})
	if len(actual) == len(expected) {
		for i, entry := range actual {
			if entry.migrationClaim != expected[i] {
				return fmt.Errorf("migrated values changed on %s", issue.ID)
			}
		}
		return nil
	}
	return fmt.Errorf("migrated values changed on %s", issue.ID)
}

func publishMigratedRun(dir, actor string, input io.Reader) error {
	type predecessor struct {
		ID    string `json:"id"`
		Token string `json:"token"`
	}
	var request struct {
		ID      string `json:"id"`
		Token   string `json:"token"`
		Members []struct {
			ID                   string            `json:"id"`
			Token                string            `json:"token"`
			Step                 string            `json:"step"`
			Within               string            `json:"within"`
			Calls                string            `json:"calls"`
			Replaces             *predecessor      `json:"replaces"`
			ReplacesAlternatives []predecessor     `json:"replacesAlternatives"`
			ClaimLabels          []string          `json:"claimLabels"`
			ClaimValues          *[]migrationClaim `json:"claimValues"`
		} `json:"members"`
	}
	if err := json.NewDecoder(input).Decode(&request); err != nil {
		return err
	}
	return withStore(dir, false, false, func(ctx context.Context, store beads.Storage, _ selectiveCloser, _ error) error {
		return store.RunInTransaction(ctx, "Publish the migrated Dotdiw run", func(tx beads.Transaction) error {
			if err := checkWorkspaceWrite(dir); err != nil {
				return err
			}
			rows, err := snapshotWork(ctx, tx, false)
			if err != nil {
				return err
			}
			verified := func(id, token string) (map[string]any, error) {
				row := rows[id]
				if row.Issue == nil || token == "" {
					return nil, fmt.Errorf("cannot verify allocation %s", id)
				}
				role, err := adoptionRole(row.Issue)
				if err != nil || role["issueIdentity"] != token {
					return nil, fmt.Errorf("cannot verify allocation %s", id)
				}
				return role, nil
			}
			root, err := verified(request.ID, request.Token)
			if err != nil {
				return err
			}
			members := make(map[string]string, len(request.Members))
			for _, member := range request.Members {
				members[member.ID] = member.Token
			}
			if len(members) == 0 || len(members) != len(request.Members) {
				return errors.New("the publication needs distinct original member allocations")
			}
			roles := make(map[string]map[string]any, len(members))
			for _, member := range request.Members {
				role, err := verified(member.ID, member.Token)
				if err != nil {
					return err
				}
				within, _ := role["within"].(string)
				calls, _ := role["calls"].(string)
				if role["run"] != request.ID || role["runIdentity"] != request.Token ||
					role["step"] != member.Step || within != member.Within || calls != member.Calls {
					return fmt.Errorf("cannot verify the published role of %s", member.ID)
				}
				if within != "" && (members[within] == "" ||
					role["withinIdentity"] != members[within] || !blocks(rows[within], member.ID)) {
					return fmt.Errorf("cannot verify the published caller of %s", member.ID)
				}
				if member.ClaimValues != nil {
					if err := verifyMigrationClaims(rows[member.ID].Issue, member.ClaimLabels, *member.ClaimValues); err != nil {
						return err
					}
				}
				binding := map[string]any{"step": member.Step}
				if within != "" {
					binding["within"] = within
				}
				if calls != "" {
					binding["calls"] = calls
				}
				roles[member.ID] = binding
			}
			if old, ok := root["pouredMembers"].(map[string]any); ok {
				bindings, _ := root["pouredRoles"].(map[string]any)
				remaining := maps.Clone(old)
				changed := false
				for _, member := range request.Members {
					if remaining[member.ID] == member.Token && reflect.DeepEqual(bindings[member.ID], roles[member.ID]) {
						delete(remaining, member.ID)
						continue
					}
					candidates := slices.Clone(member.ReplacesAlternatives)
					if member.Replaces != nil {
						candidates = append(candidates, *member.Replaces)
					}
					matches := make(map[string]bool)
					for _, former := range candidates {
						if former.Token != "" && remaining[former.ID] == former.Token {
							matches[former.ID] = true
						}
					}
					if len(matches) != 1 {
						return fmt.Errorf("the migrated role of %s disagrees with the saved publication", member.ID)
					}
					for id := range matches {
						delete(remaining, id)
					}
					changed = true
				}
				if len(remaining) != 0 {
					return errors.New("the migrated inventory disagrees with an existing publication")
				}
				if !changed {
					return nil
				}
			} else if root["publicationPending"] != true {
				return errors.New("the root has no pending migration publication")
			}
			delete(root, "publicationPending")
			root["pouredMembers"], root["pouredRoles"], root["whole"] = members, roles, true
			encoded, err := json.Marshal(root)
			if err != nil {
				return err
			}
			return writePourRole(ctx, tx, actor, rows[request.ID], encoded)
		})
	})
}

type commentTransaction interface {
	DotdiwComment(context.Context, *beads.Issue, string, string, string, string) (*types.Comment, string, error)
}

func writeComment(dir, actor string, input io.Reader, output io.Writer) error {
	var request struct {
		Item       string
		Submission string
		Body       string
		After      string
	}
	if err := json.NewDecoder(input).Decode(&request); err != nil {
		return err
	}
	if request.Submission == "" || strings.TrimSpace(request.Body) == "" {
		return errors.New("comment body and submission are required")
	}
	// The native column takes a UUID-sized string. Its reserved value is
	// deterministic across processes, retries and Beads workspace restores.
	reserved := commentID(request.Submission)
	reply := struct {
		Comment *types.Comment `json:"comment,omitempty"`
		Reason  string         `json:"reason,omitempty"`
	}{}
	err := withStore(dir, false, true, func(ctx context.Context, store beads.Storage, _ selectiveCloser, restricted error) error {
		if restricted != nil {
			reply.Reason = "permission-denied"
			return nil
		}
		return store.RunInTransaction(ctx, "bd: comment "+request.Item, func(tx beads.Transaction) error {
			writer, ok := tx.(commentTransaction)
			if !ok {
				reply.Reason = "unsupported"
				return nil
			}
			// Resolve the address under the same gate and transaction as the insert.
			id, err := utils.ResolvePartialIDExact(ctx, tx, request.Item)
			if err != nil {
				reply.Reason = "item-not-found"
				return nil
			}
			issue, err := tx.GetIssue(ctx, id)
			if err != nil {
				return err
			}
			if issue == nil {
				reply.Reason = "item-not-found"
				return nil
			}
			comment, reason, err := writer.DotdiwComment(ctx, issue, reserved, actor, request.Body, request.After)
			reply.Comment, reply.Reason = comment, reason
			return err
		})
	})
	if err != nil {
		return err
	}
	return json.NewEncoder(output).Encode(reply)
}

type messageTransaction interface {
	DotdiwPrefixed(context.Context, *beads.Issue, string, string, string, string, string) (*embeddeddolt.DotdiwHeld, string, error)
	DotdiwPrefixedRead(context.Context, string, string, string) ([]*embeddeddolt.DotdiwHeld, error)
	DotdiwExpunge(context.Context, *beads.Issue, string, string) (*embeddeddolt.DotdiwHeld, string, error)
}

// commentID is the native id one submission reserves, for a plain comment
// or a prefixed message alike: one submission names one message.
func commentID(submission string) string {
	digest := sha256.Sum256([]byte("dotdiw-comment\x00" + submission))
	raw := hex.EncodeToString(digest[:16])
	return raw[:8] + "-" + raw[8:12] + "-" + raw[12:16] + "-" + raw[16:20] + "-" + raw[20:]
}

// heldMessages posts, reads or expunges the task's prefixed messages. None of
// it changes the task, and none of it reaches a versioned table.
func heldMessages(dir, actor string, input io.Reader, output io.Writer) error {
	var request struct {
		Op         string
		Item       string
		Submission string
		Prefix     string
		Body       string
		ID         string
	}
	if err := json.NewDecoder(input).Decode(&request); err != nil {
		return err
	}
	writes := request.Op == "post" || request.Op == "expunge"
	switch {
	case request.Op == "post" && (request.Submission == "" || request.Prefix == "" || request.Body == ""):
		return errors.New("a prefixed message needs a submission, a prefix and a body")
	case request.Op == "expunge" && request.ID == "":
		return errors.New("an expunging needs the message id")
	case !writes && request.Op != "read":
		return errors.New("the operation is post, read or expunge")
	}
	reply := struct {
		Message  *embeddeddolt.DotdiwHeld   `json:"message,omitempty"`
		Messages []*embeddeddolt.DotdiwHeld `json:"messages,omitempty"`
		Reason   string                     `json:"reason,omitempty"`
	}{}
	err := withStore(dir, false, true, func(ctx context.Context, store beads.Storage, _ selectiveCloser, restricted error) error {
		transaction := store.RunInTransaction
		if restricted != nil {
			reader, ok := store.(interface {
				ReadDotdiwWork(context.Context, string, func(beads.Transaction) error) error
			})
			if writes || !ok {
				reply.Reason = "permission-denied"
				return nil
			}
			transaction = reader.ReadDotdiwWork
		}
		return transaction(ctx, "bd: dotdiw message "+request.Item, func(tx beads.Transaction) error {
			held, ok := tx.(messageTransaction)
			if !ok {
				reply.Reason = "unsupported"
				return nil
			}
			id, err := utils.ResolvePartialIDExact(ctx, tx, request.Item)
			if err != nil {
				reply.Reason = "item-not-found"
				return nil
			}
			issue, err := tx.GetIssue(ctx, id)
			if err != nil {
				return err
			}
			if issue == nil {
				reply.Reason = "item-not-found"
				return nil
			}
			switch request.Op {
			case "post":
				reply.Message, reply.Reason, err = held.DotdiwPrefixed(ctx, issue, commentID(request.Submission), request.Submission, actor, request.Prefix, request.Body)
			case "expunge":
				reply.Message, reply.Reason, err = held.DotdiwExpunge(ctx, issue, request.ID, actor)
			default:
				reply.Messages, err = held.DotdiwPrefixedRead(ctx, issue.ID, request.ID, request.Prefix)
				if reply.Messages == nil {
					reply.Messages = []*embeddeddolt.DotdiwHeld{}
				}
			}
			return err
		})
	})
	if err != nil {
		return err
	}
	return json.NewEncoder(output).Encode(reply)
}

func main() {
	var err error
	switch {
	case len(os.Args) == 2 && os.Args[1] == "comment-probe":
		fmt.Println("dotdiw-beads-comments-v4")
	case len(os.Args) == 4 && os.Args[1] == "comments" && os.Args[3] != "":
		gateWait = 20 * time.Second
		err = writeComment(os.Args[2], os.Args[3], os.Stdin, os.Stdout)
	case len(os.Args) == 4 && os.Args[1] == "messages" && os.Args[3] != "":
		gateWait = 20 * time.Second
		err = heldMessages(os.Args[2], os.Args[3], os.Stdin, os.Stdout)
	case len(os.Args) == 4 && os.Args[1] == "retire-pour":
		var archive string
		archive, err = retirePour(os.Args[2], os.Args[3])
		if err == nil {
			_, err = fmt.Fprintf(os.Stdout, "Retired pour %s. Its partial receipt is in %s.\n", os.Args[3], archive)
		}
	case len(os.Args) == 3 && os.Args[1] == "probe":
		err = withStore(os.Args[2], false, true, func(ctx context.Context, store beads.Storage, _ selectiveCloser, restricted error) error {
			transaction := store.RunInTransaction
			if restricted != nil {
				reader, ok := store.(interface {
					ReadDotdiwWork(context.Context, string, func(beads.Transaction) error) error
				})
				if !ok {
					return restricted
				}
				transaction = reader.ReadDotdiwWork
			}
			if err := transaction(ctx, "Check the Dotdiw pick writer", func(tx beads.Transaction) error {
				if _, supported := tx.(checkedTransaction); !supported {
					return errors.New("the native store cannot check managed work")
				}
				if _, supported := tx.(dependencyEvidenceTransaction); !supported {
					return errors.New("the native store cannot read dependency evidence")
				}
				if _, supported := tx.(managedReadinessTransaction); !supported {
					return errors.New("the native store cannot check proposed work")
				}
				return nil
			}); err != nil {
				return err
			}
			_, err := fmt.Fprintf(os.Stdout, "beads-1.4.0-rc.4-picks-v%d\n", workProtocol)
			return err
		})
	case len(os.Args) == 4 && os.Args[1] == "publish-migrated-run" && os.Args[3] != "":
		err = publishMigratedRun(os.Args[2], os.Args[3], os.Stdin)
	case len(os.Args) == 4 && os.Args[1] == "adopt-inventory" && os.Args[3] != "":
		err = adoptInventory(os.Args[2], os.Args[3], os.Stdin)
		if err == nil {
			fmt.Fprintln(os.Stdout, "Verified the original run inventory.")
		}
	case len(os.Args) == 4 && os.Args[1] == "activate" && os.Args[3] != "":
		err = activateRun(os.Args[2], os.Args[3], os.Stdin, os.Stdout)
	case (len(os.Args) == 4 || len(os.Args) == 5) && os.Args[1] == "work" && os.Args[3] != "":
		var probes []migrationAllocation
		if len(os.Args) == 5 {
			if err = json.Unmarshal([]byte(os.Args[4]), &probes); err != nil {
				break
			}
		}
		err = withStore(os.Args[2], false, true, func(ctx context.Context, store beads.Storage, _ selectiveCloser, restricted error) error {
			history := enableRelationshipHistory(os.Args[2], store)
			return work(ctx, store, os.Args[2], os.Args[3], os.Stdin, os.Stdout, history, restricted, probes)
		})
	case len(os.Args) == 3 && os.Args[2] != "":
		err = withStore(os.Args[1], true, false, func(ctx context.Context, store beads.Storage, closer selectiveCloser, _ error) error {
			return record(ctx, store, closer, os.Args[1], os.Args[2], os.Stdin, os.Stdout)
		})
	default:
		fmt.Fprintln(os.Stderr, "usage: dotdiw-beads-picks [activate|work|adopt-inventory|comments|messages] <beads-directory> <actor> | probe <beads-directory> | retire-pour <beads-directory> <attempt> | comment-probe")
		os.Exit(2)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
