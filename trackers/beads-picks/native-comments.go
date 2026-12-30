//go:build cgo

// SPDX-License-Identifier: Apache-2.0

package embeddeddolt

import (
	"context"
	"encoding/json"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/steveyegge/beads/internal/storage/domain"
	"github.com/steveyegge/beads/internal/storage/domain/db"
	"github.com/steveyegge/beads/internal/storage/issueops"
	"github.com/steveyegge/beads/internal/types"
)

// DotdiwComment appends with a reserved native ID, or returns the existing
// record. It stages only comment rows, leaving the task revision untouched.
func (t *embeddedTransaction) DotdiwComment(ctx context.Context, issue *types.Issue, id, author, body, after string) (*types.Comment, string, error) {
	wisp := issueops.IsWisp(issue)
	opts := domain.CommentOpts{UseWispsTable: wisp}
	repo := db.NewCommentSQLRepository(t.tx)
	listed, err := repo.ListByIssueIDs(ctx, []string{issue.ID}, opts)
	if err != nil {
		return nil, "", err
	}
	anchored := after == ""
	var existing *types.Comment
	for _, comment := range listed[issue.ID] {
		if comment.ID == after {
			anchored = true
		}
		if comment.ID == id {
			existing = comment
		}
	}
	if !anchored {
		return nil, "changed-since-read", nil
	}
	if existing != nil {
		if existing.Text != body {
			return nil, "submission-conflict", nil
		}
		return existing, "", nil
	}
	table := "comments"
	if wisp {
		table = "wisp_comments"
	}
	var elsewhere int
	if err := t.tx.QueryRowContext(ctx, `
		SELECT (SELECT COUNT(*) FROM comments WHERE id = ?)
		     + (SELECT COUNT(*) FROM wisp_comments WHERE id = ?)
	`, id, id).Scan(&elsewhere); err != nil {
		return nil, "", err
	}
	if elsewhere != 0 {
		return nil, "submission-conflict", nil
	}
	if held, err := issueops.GetLocalMetadataInTx(ctx, t.tx, dotdiwHeldKey+id); err != nil || held != "" {
		return nil, "submission-conflict", err
	}
	created, err := issueops.NextLiveCommentTime(ctx, t.tx, table, issue.ID, time.Now())
	if err != nil {
		return nil, "", err
	}
	comment, err := repo.InsertRecord(ctx, &types.Comment{
		ID: id, IssueID: issue.ID, Author: author, Text: body, CreatedAt: created,
	}, opts)
	if err != nil {
		return nil, "", err
	}
	if !wisp {
		t.dirty.MarkDirty(table)
	}
	return comment, "", nil
}

// Prefixed messages live in local_metadata, which Beads keeps dolt_ignored:
// no Dolt commit, push or history ever holds them, so an expunged text is
// gone from every look-up and history the tracker keeps. The record and its
// text are separate keys, so the text can take the column's whole 65,535
// bytes, and expunging deletes the text's key and leaves the record as the
// mark. The record's key is the message id, which is the id a plain comment
// with the same submission would take: one submission names one message.
const (
	dotdiwHeldKey    = "dotdiw.message."
	dotdiwHeldText   = "dotdiw.message-text."
	dotdiwHeldPlaces = "dotdiw.message-places"
)

// DotdiwHeld is a prefixed message, or the mark an expunging leaves of it.
type DotdiwHeld struct {
	ID         string  `json:"id"`
	Issue      string  `json:"issue"`
	Submission string  `json:"submission"`
	Prefix     string  `json:"prefix"`
	Author     string  `json:"author,omitempty"`
	CreatedAt  string  `json:"createdAt"`
	Place      int64   `json:"place"`
	ExpungedAt string  `json:"expungedAt,omitempty"`
	ExpungedBy string  `json:"expungedBy,omitempty"`
	Body       *string `json:"body,omitempty"`
}

func dotdiwNow() string {
	return time.Now().UTC().Format("2006-01-02T15:04:05.000000Z")
}

// dotdiwUnversioned says whether local_metadata is dolt_ignored here. A
// prefixed text is never written where a Dolt commit could take it.
func (t *embeddedTransaction) dotdiwUnversioned(ctx context.Context) (bool, error) {
	var ignored int
	if err := t.tx.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM dolt_ignore WHERE pattern = 'local_metadata' AND ignored = true",
	).Scan(&ignored); err != nil {
		return false, err
	}
	return ignored == 1, nil
}

func (t *embeddedTransaction) dotdiwHeld(ctx context.Context, id string) (*DotdiwHeld, error) {
	raw, err := issueops.GetLocalMetadataInTx(ctx, t.tx, dotdiwHeldKey+id)
	if err != nil || raw == "" {
		return nil, err
	}
	var held DotdiwHeld
	if err := json.Unmarshal([]byte(raw), &held); err != nil {
		return nil, err
	}
	held.Body = nil
	if held.ExpungedAt == "" {
		var body string
		err := t.tx.QueryRowContext(ctx,
			"SELECT value FROM local_metadata WHERE `key` = ?", dotdiwHeldText+id,
		).Scan(&body)
		if err != nil {
			return nil, err
		}
		held.Body = &body
	}
	return &held, nil
}

func (t *embeddedTransaction) dotdiwSave(ctx context.Context, held *DotdiwHeld) error {
	record := *held
	record.Body = nil
	raw, err := json.Marshal(record)
	if err != nil {
		return err
	}
	return issueops.SetLocalMetadataInTx(ctx, t.tx, dotdiwHeldKey+held.ID, string(raw))
}

// dotdiwCommented says whether a plain comment holds this id.
func (t *embeddedTransaction) dotdiwCommented(ctx context.Context, id string) (bool, error) {
	var count int
	err := t.tx.QueryRowContext(ctx, `
		SELECT (SELECT COUNT(*) FROM comments WHERE id = ?)
		     + (SELECT COUNT(*) FROM wisp_comments WHERE id = ?)
	`, id, id).Scan(&count)
	return count != 0, err
}

// DotdiwPrefixed keeps a prefixed message, or returns the one its submission
// already names. It touches neither the task nor any versioned table.
func (t *embeddedTransaction) DotdiwPrefixed(ctx context.Context, issue *types.Issue, id, submission, author, prefix, body string) (*DotdiwHeld, string, error) {
	if ok, err := t.dotdiwUnversioned(ctx); err != nil || !ok {
		return nil, "unsupported", err
	}
	if taken, err := t.dotdiwCommented(ctx, id); err != nil || taken {
		return nil, "submission-conflict", err
	}
	held, err := t.dotdiwHeld(ctx, id)
	if err != nil {
		return nil, "", err
	}
	if held != nil {
		if held.ExpungedAt != "" || held.Issue != issue.ID || held.Prefix != prefix || held.Body == nil || *held.Body != body {
			return nil, "submission-conflict", nil
		}
		return held, "", nil
	}
	places, err := issueops.GetLocalMetadataInTx(ctx, t.tx, dotdiwHeldPlaces)
	if err != nil {
		return nil, "", err
	}
	var place int64
	if places != "" {
		if place, err = strconv.ParseInt(places, 10, 64); err != nil {
			return nil, "", err
		}
	}
	place++
	if err := issueops.SetLocalMetadataInTx(ctx, t.tx, dotdiwHeldPlaces, strconv.FormatInt(place, 10)); err != nil {
		return nil, "", err
	}
	held = &DotdiwHeld{
		ID: id, Issue: issue.ID, Submission: submission, Prefix: prefix,
		Author: author, CreatedAt: dotdiwNow(), Place: place, Body: &body,
	}
	if err := t.dotdiwSave(ctx, held); err != nil {
		return nil, "", err
	}
	if err := issueops.SetLocalMetadataInTx(ctx, t.tx, dotdiwHeldText+id, body); err != nil {
		return nil, "", err
	}
	return held, "", nil
}

// DotdiwPrefixedRead returns one message of the task by its id, or every
// message of the task under the prefix, in the order they were kept.
func (t *embeddedTransaction) DotdiwPrefixedRead(ctx context.Context, issue, id, prefix string) ([]*DotdiwHeld, error) {
	found := []*DotdiwHeld{}
	if id != "" {
		held, err := t.dotdiwHeld(ctx, id)
		if err != nil {
			return nil, err
		}
		if held != nil && held.Issue == issue {
			found = append(found, held)
		}
		return found, nil
	}
	rows, err := t.tx.QueryContext(ctx,
		"SELECT `key` FROM local_metadata WHERE `key` LIKE ?", dotdiwHeldKey+"%")
	if err != nil {
		return nil, err
	}
	var ids []string
	for rows.Next() {
		var key string
		if err := rows.Scan(&key); err != nil {
			rows.Close()
			return nil, err
		}
		ids = append(ids, strings.TrimPrefix(key, dotdiwHeldKey))
	}
	if err := rows.Close(); err != nil {
		return nil, err
	}
	for _, each := range ids {
		held, err := t.dotdiwHeld(ctx, each)
		if err != nil {
			return nil, err
		}
		if held != nil && held.Issue == issue && held.Prefix == prefix {
			found = append(found, held)
		}
	}
	sort.Slice(found, func(i, j int) bool { return found[i].Place < found[j].Place })
	return found, nil
}

// DotdiwExpunge deletes a prefixed message's text and keeps its record as
// the mark. A plain comment is in the Dolt history, which this never
// rewrites, so it is refused and nothing changes.
func (t *embeddedTransaction) DotdiwExpunge(ctx context.Context, issue *types.Issue, id, actor string) (*DotdiwHeld, string, error) {
	held, err := t.dotdiwHeld(ctx, id)
	if err != nil {
		return nil, "", err
	}
	if held == nil || held.Issue != issue.ID {
		listed, err := db.NewCommentSQLRepository(t.tx).ListByIssueIDs(ctx, []string{issue.ID},
			domain.CommentOpts{UseWispsTable: issueops.IsWisp(issue)})
		if err != nil {
			return nil, "", err
		}
		for _, comment := range listed[issue.ID] {
			if comment.ID == id {
				return nil, "unsupported", nil
			}
		}
		return nil, "message-not-found", nil
	}
	if held.ExpungedAt != "" {
		return held, "", nil
	}
	held.ExpungedAt, held.ExpungedBy, held.Author, held.Body = dotdiwNow(), actor, "", nil
	if err := t.dotdiwSave(ctx, held); err != nil {
		return nil, "", err
	}
	if _, err := t.tx.ExecContext(ctx, "DELETE FROM local_metadata WHERE `key` = ?", dotdiwHeldText+id); err != nil {
		return nil, "", err
	}
	return held, "", nil
}
