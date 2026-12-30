package tck

import (
	"encoding/json"
	"list"
	"strings"
)

// A saved tracker history given as input (a document with initial and
// events) is held to these laws.
histories: {for name, docs in input if !strings.HasSuffix(name, ".jsonl") if docs[0].initial != _|_ if docs[0].events != _|_ {
	"\(name)": #TrackerHistory & docs[0]
}}

// An independently checkable history. Requests, replies and saved snapshots
// are observations. Each transition uses the preceding saved snapshot as
// input. No verdict, admission decision or expected state is trusted from YAML.
#TrackerHistory: {
	initial: #HistoryState
	events: list.MinItems(1) & [...#HistoryEvent]
	let snapshots = [initial, for event in events {event.saved}]
	validation: [for index, event in events {
		#HistoryTransition & {prior: snapshots[index], entry: event}
	}]
}

#HistoryState: [string]: #HistoryItem
#HistoryItem: {
	status: #WorkState
	title:  string
	parent: *null | string
	needs: *[] | list.UniqueItems & [...string]
	values: *[] | [...{label: string, text: string}]
	assignee: *null | string
	messages: *[] | [...#HistoryMessage]
}
#HistoryMessage: {
	message:    string
	submission: string
	// As its poster wrote it; null where none was given.
	prefix: *null | string
	// An expunged message is its mark alone: nothing of its text or author.
	expunged: *false | bool
	if !expunged {
		body:   string
		author: string
	}
}
#HistoryEvent: {
	operation: "create-item" | "show-item" | "list-items" | "ready-items" | "close-item" |
		"update-item" | "add-need" | "record-values" | "record-claim" |
		"open-tracker" | "describe-tracker" | "add-message" | "write-item-message" |
		"get-message" | "list-messages" | "read-item-messages" | "expunge-message" |
		"expunge-item-message"
	request: {[string]: _}
	reply: {status: #Status, summary: string, ...}
	saved: #HistoryState
}

#HistoryTransition: {
	prior: #HistoryState
	entry: #HistoryEvent
	let previous = prior
	let persisted = entry.saved
	let request = entry.request
	let reply = entry.reply
	let fields = surface[entry.operation]
	wire: [
		for key, _ in request {true & list.Contains(fields.request, key)},
		for key in fields.requireRequest {true & (request[key] != _|_)},
		for key, _ in reply {true & list.Contains(fields.response, key)},
		for key in fields.requireResponse {true & (reply[key] != _|_)},
	]
	let isQuery = list.Contains([
		"show-item", "list-items", "ready-items", "open-tracker", "describe-tracker",
		"get-message", "list-messages", "read-item-messages",
	], entry.operation)
	if isQuery {
		protected: #HistoryAgreement & {before: previous, after: persisted, excluded: []}
	}
	if list.Contains(["show-item", "list-items", "ready-items", "open-tracker", "describe-tracker"], entry.operation) {
		status: "completed" & reply.status
	}
	if entry.operation == "describe-tracker" {identified: string & reply.info.name}
	if entry.operation == "create-item" {
		status: "completed" & reply.status
		let allocated = reply.item.id
		fresh: true & (previous[allocated] == _|_)
		let saved = persisted[allocated]
		created: #HistoryItem & saved & {status: "open", title: request.title}
		acknowledgedTitle:  saved.title & reply.item.title
		acknowledgedStatus: saved.status & reply.item.status
		if request.parent != _|_ {
			parent:       saved.parent & request.parent
			parentExists: true & (previous[request.parent] != _|_)
		}
		if request.parent == _|_ {parent: null & saved.parent}
		protected: #HistoryAgreement & {before: previous, after: persisted, excluded: [allocated]}
	}
	if entry.operation == "show-item" {
		let seen = previous[request.id]
		seenId:     request.id & reply.item.id
		seenTitle:  seen.title & reply.item.title
		seenStatus: seen.status & reply.item.status
		if reply.item.needs != _|_ {needs: seen.needs & reply.item.needs}
		if reply.item.parent != _|_ {parent: seen.parent & reply.item.parent}
	}
	if entry.operation == "list-items" {
		reported: list.UniqueItems & [for row in reply.items {row.id}]
		let listing = {
			scope: *"open" | string
			if request.scope != _|_ {scope: request.scope}
		}
		if listing.scope == "all" && request.limit == _|_ && request.parent == _|_ && request.run == _|_ {
			complete: true & (len(reported) == len(previous))
		}
		everyReturnedItem: [for row in reply.items {
			let known = previous[row.id]
			{title: known.title & row.title, status: known.status & row.status}
		}]
	}
	if entry.operation == "ready-items" {
		required: list.UniqueItems & [for id, item in previous if item.status == "open" {
			let gate = #HistoryPrerequisites & {workspace: previous, target: id, proposed: item}
			if gate.admitted {id}
		}]
		reported: list.UniqueItems & [for row in reply.items {row.id}]
		let actual = reported
		complete: true & (len(required) == len(actual))
		exact: [for id in required {true & list.Contains(actual, id)}]
	}
	if entry.operation == "close-item" || entry.operation == "update-item" {
		let targetId = request.id
		let item = previous[targetId]
		let saved = persisted[targetId]
		let outstanding = [for _, child in previous if child.parent == targetId && child.status != "closed" {child}]
		let edit = {
			dropParent: *false | bool
			if request.dropParent != _|_ {dropParent: request.dropParent}
			parent: null | string
			if dropParent {parent: null}
			if !dropParent && request.parent != _|_ {parent: request.parent}
			if !dropParent && request.parent == _|_ {parent: item.parent}
			needs: [...string]
			if request.dropNeeds != _|_ {needs: [for id in item.needs if !list.Contains(request.dropNeeds, id) {id}]}
			if request.dropNeeds == _|_ {needs: item.needs}
		}
		let gate = #HistoryPrerequisites & {workspace: previous, target: targetId, proposed: edit}
		let rules = {
			if entry.operation == "close-item" {intent: "close"}
			if entry.operation == "update-item" && request.status == "in_progress" {intent: "start"}
			if entry.operation == "update-item" && request.status == "open" {intent: "reopen"}
			if entry.operation == "update-item" && request.status == _|_ {intent: "assign"}
		}
		let shape = #WorkTransition & {
			before:      item.status, action: rules.intent, prerequisiteDone: gate.admitted
			ownerAllows: true, childrenDone:  len(outstanding) == 0
		}
		if shape.admitted {decision: "completed" & reply.status}
		if !shape.admitted {decision: ("blocked" | "failed") & reply.status}
		state: shape.after & saved.status
		protected: #HistoryAgreement & {before: previous, after: persisted, excluded: [targetId]}
		if !shape.admitted {unchanged: true & (json.Marshal(item) == json.Marshal(saved))}
		if shape.admitted && request.title != _|_ {title: saved.title & request.title}
		if shape.admitted && request.assignee != _|_ {assignee: saved.assignee & request.assignee}
		if shape.admitted && request.title == _|_ {title: saved.title & item.title}
		if shape.admitted && request.assignee == _|_ {assignee: saved.assignee & item.assignee}
		if shape.admitted {
			unchangedEvidence: saved & {values: item.values, messages: item.messages}
			needs:  edit.needs & saved.needs
			parent: edit.parent & saved.parent
		}

		if entry.operation == "close-item" && shape.admitted && item.status != "closed" {
			witness: true & list.Contains(reply.closedIds, targetId)
		}
		if entry.operation == "close-item" && (!shape.admitted || item.status == "closed") &&
			reply.closedIds != _|_ {emptyWitness: [] & reply.closedIds}
	}
	if entry.operation == "add-need" {
		let targetId = request.id
		let dependency = request.needs
		let item = previous[targetId]
		let saved = persisted[targetId]
		let graph = {for id, work in previous {"\(id)": work.needs}}
		let cycle = (#Reaches & {edges: graph, current: [dependency], target: targetId, visited: []}).found
		if !cycle {
			decision: "completed" & reply.status
			updated: [for need in item.needs {need}, if !list.Contains(item.needs, dependency) {dependency}] & saved.needs
			sameFields: saved & {status: item.status, title: item.title, parent: item.parent
				values: item.values, assignee: item.assignee, messages: item.messages
			}
		}
		if cycle {
			decision:  ("blocked" | "failed") & reply.status
			unchanged: true & (json.Marshal(item) == json.Marshal(saved))
		}
		protected: #HistoryAgreement & {before: previous, after: persisted, excluded: [targetId]}
	}
	if entry.operation == "record-claim" || entry.operation == "record-values" {
		let targetId = request.id
		let item = previous[targetId]
		let saved = persisted[targetId]
		let guard = {
			required: *false | bool
			if request.requireOpen != _|_ {required: request.requireOpen}
		}
		let guarded = entry.operation == "record-claim" || guard.required
		let allows = !guarded || item.status != "closed"
		if allows {decision: "completed" & reply.status}
		if !allows {decision: ("blocked" | "failed") & reply.status}
		if !allows {unchanged: true & (json.Marshal(item) == json.Marshal(saved))}
		if allows {
			sameFields: saved & {status: item.status, title: item.title, parent: item.parent
				needs: item.needs, assignee: item.assignee, messages: item.messages
			}
			let changed = {for row in request.values {"\(row.label)": row.text}}
			want: {
				for row in item.values if changed[row.label] == _|_ {"\(row.label)": row.text}
				for label, text in changed if text != "" {"\(label)": text}
			}
			got: {for row in saved.values {"\(row.label)": row.text}}
			let known = want
			let copy = got
			complete: true & (len(want) == len(got))
			agrees: [for label, text in known {text & copy[label]}]
		}
		protected: #HistoryAgreement & {before: previous, after: persisted, excluded: [targetId]}
	}
	if entry.operation == "write-item-message" || entry.operation == "add-message" {
		let discussion = request.id
		let oldItem = previous[discussion]
		let newItem = persisted[discussion]
		let wanted = {
			prefix: *null | string
			if request.prefix != _|_ {prefix: request.prefix}
		}.prefix
		let priorPosts = [for id, item in previous for posted in item.messages
			if posted.submission == request.submissionId {{issue: id, stored: posted}}]
		if len(priorPosts) == 0 {
			status:    "completed" & reply.status
			newAuthor: string & reply.message.author.name
			thread:    discussion & reply.message.itemId
			fresh: true & (!list.Contains([
				for _, item in previous for post in item.messages {post.message},
			], reply.message.messageId))
			history: list.Concat([oldItem.messages, [{
				message:    reply.message.messageId
				submission: request.submissionId
				prefix:     wanted
				body:       request.body
				author:     reply.message.author.name
			}]]) & newItem.messages
			body:   request.body & reply.message.body
			prefix: (#GivenPrefix & {found: reply.message}).prefix & wanted
			// Saved with the prefix as written, or none: compared, not merged,
			// so a prefix left out of what was saved is not taken for one kept.
			let savedPost = [for note in newItem.messages if note.message == reply.message.messageId {note}]
			savedOnce: true & (len(savedPost) == 1)
			if len(savedPost) == 1 {savedPrefix: true & (savedPost[0].prefix == wanted)}
		}
		if len(priorPosts) == 1 {
			let original = priorPosts[0]
			// The same text under the same prefix on the same task, while the
			// message stands; its body is read only where it still has one.
			let storedBody = {
				body: *"" | string
				if !original.stored.expunged {body: original.stored.body}
			}.body
			let same = original.issue == discussion && !original.stored.expunged &&
				storedBody == request.body && original.stored.prefix == wanted
			if same {
				status:   "completed" & reply.status
				replayed: original.stored.message & reply.message.messageId
				thread:   discussion & reply.message.itemId
				body:     storedBody & reply.message.body
				author:   original.stored.author & reply.message.author.name
			}
			if !same {
				status: ("failed" | "blocked") & reply.status
				reason: "submission-conflict" & reply.reason
			}
			history: oldItem.messages & newItem.messages
		}
		uniquePrior: true & (len(priorPosts) <= 1)
		unchangedTask: newItem & {title: oldItem.title, status: oldItem.status, parent: oldItem.parent
			assignee: oldItem.assignee, needs: oldItem.needs, values: oldItem.values
		}
		protected: #HistoryAgreement & {before: previous, after: persisted, excluded: [discussion]}
	}
	if entry.operation == "expunge-message" || entry.operation == "expunge-item-message" {
		let discussion = request.id
		let oldItem = previous[discussion]
		let newItem = persisted[discussion]
		let targets = [for note in oldItem.messages if note.message == request.messageId {note}]
		if len(targets) == 0 {
			status:  ("failed" | "blocked") & reply.status
			reason:  "message-not-found" & reply.reason
			history: oldItem.messages & newItem.messages
		}
		if len(targets) == 1 {
			let target = targets[0]
			let marked = {message: target.message, submission: target.submission, prefix: target.prefix, expunged: true}
			status: "completed" & reply.status
			// Its text gone, its mark in its place, every other message as it was.
			history: [for note in oldItem.messages {
				[if note.message == request.messageId {marked}, note][0]
			}] & newItem.messages
			mark: #ReturnedMessage & {expected: marked, found: reply.message, task: discussion}
			let kept = [for note in newItem.messages if note.message == request.messageId {note}]
			markOnce: true & (len(kept) == 1)
			if len(kept) == 1 {
				markPrefix:   true & (kept[0].prefix == target.prefix)
				markExpunged: true & kept[0].expunged
			}
		}
		unchangedTask: newItem & {title: oldItem.title, status: oldItem.status, parent: oldItem.parent
			assignee: oldItem.assignee, needs: oldItem.needs, values: oldItem.values
		}
		protected: #HistoryAgreement & {before: previous, after: persisted, excluded: [discussion]}
	}
	if entry.operation == "get-message" || entry.operation == "list-messages" || entry.operation == "read-item-messages" {
		let discussion = request.id
		let notes = previous[discussion].messages
		let filterId = {
			id: *null | string
			if request.messageId != _|_ {id: request.messageId}
		}.id
		let filterPrefix = {
			prefix: *null | string
			if request.prefix != _|_ {prefix: request.prefix}
		}.prefix
		// By its ID, a message whatever its prefix; otherwise only the
		// messages with the prefix asked for, none asked for meaning none.
		let matches = [for note in notes
			if filterId == null || filterId == note.message
			if (filterId != null && filterPrefix == null) || filterPrefix == note.prefix {note}]
		if entry.operation == "get-message" {
			if len(matches) == 0 {status: ("failed" | "blocked") & reply.status}
			if len(matches) == 1 {
				status: "completed" & reply.status
				record: #ReturnedMessage & {expected: matches[0], found: reply.message, task: discussion}
			}
		}
		if entry.operation != "get-message" {
			status: "completed" & reply.status
			entries: [for row in reply.messages {
				let candidates = [for note in matches if note.message == row.messageId {note}]
				{unique: true & (len(candidates) == 1)
					message: #ReturnedMessage & {expected: candidates[0], found: row, task: discussion}}
			}]
			if entry.operation == "read-item-messages" {
				count: true & (len(matches) == len(reply.messages))
			}
		}
	}

}

#HistoryPrerequisites: {
	workspace: #HistoryState
	target:    string
	proposed: {parent: null | string, needs: [...string], ...}
	let state = workspace
	let ancestors = #HistoryParents & {workspace: state, next: proposed.parent, seen: [target]}
	let enclosed = list.Concat([[target], ancestors.ids])
	let needed = list.Concat([proposed.needs, for id in ancestors.ids {
		[for need in state[id].needs if !list.Contains(enclosed, need) {need}]
	}])
	let outstanding = [for id in needed if state[id] == _|_ || state[id].status != "closed" {id}]
	admitted: ancestors.verified && len(outstanding) == 0
}

#HistoryParents: {
	workspace: #HistoryState
	next:      null | string
	seen: [...string]
	ids: [...string]
	verified: bool
	if next == null {ids: [], verified: true}
	if next != null {
		let state = workspace
		let id = next
		let visited = seen
		let invalid = list.Contains(visited, id) || state[id] == _|_
		if invalid {ids: [], verified: false}
		if !invalid {
			let rest = #HistoryParents & {workspace: state, next: state[id].parent, seen: list.Concat([visited, [id]])}
			ids: list.Concat([[id], rest.ids])
			verified: rest.verified
		}
	}
}

#HistoryAgreement: {
	before: #HistoryState
	after:  #HistoryState
	excluded: [...string]
	let previous = before
	let current = after
	let skip = excluded
	backward: [for id, row in current if !list.Contains(skip, id) {
		true & (json.Marshal(previous[id]) == json.Marshal(row))
	}]
	forward: [for id, _ in previous if !list.Contains(skip, id) {true & (current[id] != _|_)}]
}

#Reaches: {
	edges: [string]: [...string]
	current: [...string]
	target: string
	visited: [...string]
	found: bool
	if list.Contains(current, target) {found: true}
	if !list.Contains(current, target) {
		let graph = edges
		let earlier = visited
		let sought = target
		let next = [for id in current if !list.Contains(earlier, id) {id}]
		if len(next) == 0 {found: false}
		if len(next) > 0 {
			let seen = list.Concat([earlier, next])
			found: (#Reaches & {
				edges: graph, target: sought, visited: seen
				current: list.Concat([for id in next {graph[id]}])
			}).found
		}
	}
}

#ReturnedMessage: {
	expected: #HistoryMessage
	found:    _
	task:     string
	id:       expected.message & found.messageId
	item:     task & found.itemId
	prefix:   expected.prefix & (#GivenPrefix & {"found": found}).prefix
	if !expected.expunged {
		body:   expected.body & found.body
		author: expected.author & found.author.name
	}
	if expected.expunged {
		mark: true & (found.body == _|_) & (found.author == _|_) & (found.expungedAt != _|_)
		submission: expected.submission & found.submissionId
	}
}
// The prefix a reply gives a message, exactly as written; null where none.
#GivenPrefix: {
	found: _
	prefix: *null | string
	if found.prefix != _|_ {prefix: found.prefix}
}
