package tracker

import "list"

#BasisEvent: {
	kind:  "read"
	name:  string
	basis: string & !=""
} | {
	kind: "edit"
	changed: list.UniqueItems & [...string]
} | {
	kind:     "submit"
	using:    string
	returned: "completed" | "failed"
}

// A history projects edits onto the evidence that authorizes this decision.
// Each relevant edit advances the epoch even if it restores an earlier value.
#BasisHistory: {
	support: list.UniqueItems & [...string]
	events: [...#BasisEvent]
	let relevant = support
	let epochs = [0, for i, _ in events {
		len([for event in events[:i+1] if event.kind == "edit"
			if len([for part in event.changed if list.Contains(relevant, part) {part}]) > 0 {event}])
	}]
	let reads = [for i, event in events if event.kind == "read" {
		{name: event.name, epoch: epochs[i], index: i, basis: event.basis}
	}]
	readNames: list.UniqueItems & [for read in reads {read.name}]
	let issued = {for read in reads {"\(read.name)": read}}

	// Unification enforces equality within an epoch. Distinct epochs
	// must yield distinct tokens, including after any restoration.
	let byEpoch = {for read in reads {"\(read.epoch)": read.basis}}
	distinctBases: list.UniqueItems & [for _, token in byEpoch {token}]
	submissions: [for i, event in events if event.kind == "submit" {
		let token = issued[event.using]
		issuedBeforeSubmit: true & (token.index < i)
		returned:           event.returned
		if token.epoch == epochs[i] {returned: "completed"}
		if token.epoch != epochs[i] {returned: "failed"}
	}]
}

// Each board shares an authority but releases have distinct evidence scopes.
// Edits outside those scopes cannot change a basis. An authority decision
// changes it only for choices that depend on that authority.
#ApprovalBoard: {
	schedule: "initial" | "same-outcome" | "other-outcome" | "already-selected"
	reads: [string]: {
		issued: {basis: string, ...}
		current: {basis: string, ...}
		waiting?: {prerequisitesMet: bool, ...}
	}
	votes: [string]: [string]: {status: string, ...}
	let actions = votes
	let form = schedule
	releases: [for shape, view in reads {
		let depends = !list.Contains(["delivery-parent", "delivery-need"], shape)
		let authorityChanged = form != "already-selected"
		let changed = depends && authorityChanged
		let ready = !depends || form != "other-outcome"
		basisChanged: changed & (view.issued.basis != view.current.basis)
		if changed {
			waiting: false & view.waiting.prerequisitesMet
			refused: ("failed" | "blocked") & actions[shape].waiting.status
			stale:   ("failed" | "blocked") & actions[shape].retry.status
		}
		if !depends && form == "initial" {
			early: "completed" & actions[shape].early.status
		}
		if ready {currentVote: "completed" & actions[shape].current.status}
		if !ready {currentVote: ("failed" | "blocked") & actions[shape].current.status}
	}]
}
