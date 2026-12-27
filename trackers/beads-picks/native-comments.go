//go:build cgo

// SPDX-License-Identifier: Apache-2.0

package embeddeddolt

import (
	"context"
	"time"

	"github.com/steveyegge/beads/internal/storage/domain"
	"github.com/steveyegge/beads/internal/storage/domain/db"
	"github.com/steveyegge/beads/internal/storage/issueops"
	"github.com/steveyegge/beads/internal/types"
)

// DotdiwComment appends with a reserved native ID, or returns the existing
// record. It stages only comment rows, leaving the task revision untouched.
func (t *embeddedTransaction) DotdiwComment(ctx context.Context, issue *types.Issue, id, author, body string) (*types.Comment, bool, error) {
	wisp := issueops.IsWisp(issue)
	opts := domain.CommentOpts{UseWispsTable: wisp}
	repo := db.NewCommentSQLRepository(t.tx)
	listed, err := repo.ListByIssueIDs(ctx, []string{issue.ID}, opts)
	if err != nil {
		return nil, false, err
	}
	for _, comment := range listed[issue.ID] {
		if comment.ID == id {
			return comment, comment.Text != body, nil
		}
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
		return nil, false, err
	}
	if elsewhere != 0 {
		return nil, true, nil
	}
	created, err := issueops.NextLiveCommentTime(ctx, t.tx, table, issue.ID, time.Now())
	if err != nil {
		return nil, false, err
	}
	comment, err := repo.InsertRecord(ctx, &types.Comment{
		ID: id, IssueID: issue.ID, Author: author, Text: body, CreatedAt: created,
	}, opts)
	if err != nil {
		return nil, false, err
	}
	if !wisp {
		t.dirty.MarkDirty(table)
	}
	return comment, false, nil
}
