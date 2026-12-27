package tracker

import (
	"list"
	"strings"
)

#SettlementPhase: "pending" | "released"

#SettlementReply: {
	status:   string
	summary?: string
	items?: [...{id: string, ...}]
	closedIds?: [...string]
	blockedBy?: [...string]
	run?: {etag?: string, ...}
	...
}

// The request may use a CLI exit code or a typed API reply. Authorization is
// the meet of the requirements on all allocations it relies on.
#SettlementAccess: {
	phase: [string]: #SettlementPhase
	openItems: [...{
		status:    "open"
		assignee?: "" | null
		metadata?: {"dotdiw_value.ref"?: _|_, ...}
		...
	}]
	actions: [...{
		operation: "ready" | "read" | "write" | "close"
		requires: [...string]
		reply:   int | #SettlementReply
		target?: string
		blocker: *null | string
		before?: string
		after?:  string
	}]
	let known = phase
	admission: [for action in actions {
		knownAllocations: [...#SettlementPhase] & [for id in action.requires {known[id]}]
		let released = len([for id in action.requires if known[id] != "released" {id}]) == 0
		let reply = action.reply
		if (reply & int) != _|_ {executable: true & ((reply == 0) == released)}
		if (reply & #SettlementReply) != _|_ {
			if action.operation == "ready" {
				readStatus: "completed" & reply.status
				eligible: released & list.Contains([for row in reply.items {row.id}], action.target)
			}
			if action.operation != "ready" {executable: true & ((reply.status == "completed") == released)}
			if !released && action.operation == "read" {uncertified: true & (reply.run.etag == _|_)}
			if action.operation == "close" {
				if released {witness: #IDs & {expected: [action.target], observed: reply.closedIds}}
				if !released {noWitness: [] & reply.closedIds}
			}
			if action.blocker != null {
				if action.operation == "close" {
					refusal:  "blocked" & reply.status
					reported: true & list.Contains(reply.blockedBy, action.blocker)
				}
				if action.operation != "close" {
					reported: true & strings.Contains(reply.summary, action.blocker)
				}
			}
		}
		if !released && action.after != _|_ {unchanged: action.before & action.after}
		if released && action.operation == "close" && action.after != _|_ {
			closed: ("closed" | "Done") & action.after
		}
	}]
}

#MigratedWorkState: {
	status: #Status
	title:  string
	values: [...{label: string, text: string}]
	reason: *null | string
	...
}

// Native release transfers ownership of the destination fields. A stale
// journal cannot regain permission to replay source writes.
#SettlementRecovery: {
	interruption: "before release" | "after release" | "after journal save"
	source:       #MigratedWorkState
	destination:  #MigratedWorkState
	observed:     #MigratedWorkState
	native: {"_status": "To Do" | "Done", summary: string, ...}
	sibling: {"_status": "Done", ...}
	if interruption == "before release" {observed: source}
	if interruption != "before release" {observed: destination}
	if observed.status == "open" {native: "_status": "To Do"}
	if observed.status == "closed" {native: "_status": "Done"}
	native: summary: observed.title
}
