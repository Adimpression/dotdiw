package tracker

import "list"

#ItemView: {
	id:                   string
	etag?:                string
	unverifiedMembership: *false | bool
	evidencePending:      *false | bool
	...
}

// Compare the public API records against the canonical exact read. Internal
// evaluation records and unversioned write receipts cannot carry a tag.
#PublicItemProjection: {
	id:       string
	disputed: *false | bool
	pending:  *null | bool
	fields: [string]: _
	omit: *[] | [...string]
	views: [string]: #ItemView
	views: show:     #ItemView
	let subject = id
	let unresolved = disputed
	let evidence = pending
	let required = fields
	let omitted = omit
	let exact = views.show
	checks: [for name, view in views if len(view.id) > 0 {
		identity:   true & (view.id == subject)
		membership: true & (view.unverifiedMembership == unresolved)
		if evidence != null {pendingMatches: true & (view.evidencePending == evidence)}
		saved: {for field, value in required {"\(field)": value & view[field]}}
		if unresolved || list.Contains(omitted, name) {tokenless: true & (view.etag == _|_)}
		if !unresolved && !list.Contains(omitted, name) {
			issued: true & (view.etag != _|_)
			token:  string & !="" & exact.etag & view.etag
		}
	}]
}

#ProjectionFrame: {
	items: [string]: #PublicItemProjection
	internal: [...{etag?: _|_, ...}]
	comparisons: [...{
		items: [...string]
		revised: [...string]
		sent: [...string]
		reply: {status: "completed" | "failed", changed: [...string], ...}
	}]
	let subjects = items
	verified: [for comparison in comparisons {
		submitted: #IDs & {
			expected: [for id in comparison.items {subjects[id].views.show.etag}]
			observed: comparison.sent
		}
		invalidated: #IDs & {
			expected: [for id in comparison.revised {subjects[id].views.show.etag}]
			observed: comparison.reply.changed
		}
		inRequest: [...true] & [for id in comparison.revised {list.Contains(comparison.items, id)}]
		if len(comparison.revised) == 0 {status: "completed" & comparison.reply.status}
		if len(comparison.revised) > 0 {status: "failed" & comparison.reply.status}
	}]
}
