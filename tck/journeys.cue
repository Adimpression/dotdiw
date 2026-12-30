package tck

import (
	"list"
	"strings"
)

// Cases generated from the paths the IDL and its model declare: one for each
// linear extension of each journey, one for each golden trace, and one for
// each story of the event-structure contract the door can produce. The step
// templates are the hand-written part: what to send to take a step, given the
// steps that came before it in the case. A template uses what an earlier step
// returned and otherwise sets up what it needs itself, so a template runs in
// every linear extension, including ones a later model introduces.

_title:   "Prepare the TCK release"
_release: "mol-tck-release"
// tck/fixtures holds two formulas.
_fixtureFormulas: 2
_uncommitted: "not committed, so nobody else can see it"

#Last: {
	before: [...{step: string, name: string}]
	step: string
	let wanted = step
	names: [for x in before if x.step == wanted {x.name}]
	found: len(names) > 0
	if found {name: names[len(names)-1]}
}

// Pour the release for a work named first, for which it surfaced: a story
// the contract calls valid.
#PourRun: {
	id: string
	_id: id
	let work = _id + "-work"
	let matched = _id + "-match"
	events: [
		{name: work, call: "name-the-work", request: {title: _title}, cesc: ["named"]},
		{name: matched, call: "match-formulas", request: {title: _title, workRef: {"$": [work, "workRef"]}}, cesc: ["surfaced"]},
		{name: _id, call: "pour-procedure", request: {ident: {"$": [matched, "pourRef"]}, workRef: {"$": [work, "workRef"]}}
			cesc: ["poured"], assert: [{path: ["stepRefs"], test: "count", value: 2}]},
	]
}

// Each template declares its inputs, `id` (the event name for the step) and
// `before` (the steps taken before it in the case), with aliases a literal
// that sets fields of those names can pass on.
_templates: [string]: {
	id: string
	before: [...{step: string, name: string}]
	events: [...#Event]
}

_templates: "step.name-the-work": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{
		name: _id, call: "name-the-work", request: {title: _title}, steps: ["step.name-the-work"]
		transition: ["transition.work-intended-to-named"], cesc: ["named"]
		assert: [{path: ["item", "title"], value: _title}]
	}]
}
_templates: "step.match-formulas": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let named = #Last & {before: _b, step: "step.name-the-work"}
	events: [{
		name: _id, call: "match-formulas", steps: ["step.match-formulas"]
		request: {title: _title, if named.found {workRef: {"$": [named.name, "workRef"]}}}
		if named.found {cesc: ["surfaced"]}
		assert: [
			{path: ["surfaced"], test: "member", each: ["formulaRef"], value: _release},
			{path: ["pourRef"], value: _release},
		]
	}]
}
_templates: "step.pour-procedure": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let named = #Last & {before: _b, step: "step.name-the-work"}
	let matched = #Last & {before: _b, step: "step.match-formulas"}
	// Pour for work named first and for which the formula surfaced, setting
	// either up if no step before did.
	let work = [if named.found {named.name}, _id + "-work"][0]
	let match = [if named.found if matched.found {matched.name}, _id + "-match"][0]
	events: list.Concat([
		[if !named.found {name: work, call: "name-the-work", request: {title: _title}, cesc: ["named"]}],
		[if !named.found || !matched.found {
			name: match, call: "match-formulas", request: {title: _title, workRef: {"$": [work, "workRef"]}}, cesc: ["surfaced"]
		}],
		[{
			name: _id, call: "pour-procedure", steps: ["step.pour-procedure"]
			request: {ident: {"$": [match, "pourRef"]}, workRef: {"$": [work, "workRef"]}}
			transition: ["transition.work-named-to-procedure-poured", "transition.molecule-none-to-poured"]
			cesc: ["poured"]
			assert: [{path: ["formulaRef"], value: _release}, {path: ["stepRefs"], test: "count", value: 2}]
		}],
	])
}
_templates: "step.notice-handmade-procedures": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "notice-handmade-procedures", steps: ["step.notice-handmade-procedures"]
		assert: [{path: ["undeclared"], test: "present"}]}]
}
_templates: "step.nudge-towards-a-formula": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "nudge-towards-a-formula", request: {text: "The title is Acceptance."}
		steps: ["step.nudge-towards-a-formula"], assert: [{path: ["nudged"], value: false}]}]
}
_templates: "step.write-formula": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let written = len([for x in before if x.step == "step.write-formula" {x}])
	events: [
		{name: _id, call: "write-formula", request: {title: "Leave the TCK release audit record \(written+1)"}
			steps: ["step.write-formula"], transition: ["transition.formula-repeated-to-written"]
			assert: [{path: ["path"], test: "present"}]},
		// A formula written is findable at once: the index lists it with the
		// fixtures.
		{name: _id + "-findable", call: "list-formulas", request: {json: true}
			transition: ["transition.formula-written-to-findable"]
			assert: [{path: ["formulaCount"], value: _fixtureFormulas + written + 1}]},
	]
}
_templates: "step.describe-and-check": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let written = #Last & {before: _b, step: "step.write-formula"}
	events: [{
		name: _id, call: "describe-and-check", request: {mode: "quiet"}, steps: ["step.describe-and-check"]
		if !written.found {assert: [{path: ["problems"], value: []}]}
		if written.found {
			// The formula written is not committed: the check refuses to take
			// a formula one person holds for one the project holds.
			status: ["blocked"]
			rejects: ["antitrace.formula-held-by-one-person"]
			assert: [{path: ["problems"], test: "member", each: ["what"], value: _uncommitted}]
		}
	}]
}
_templates: "step.commit-formula": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let written = #Last & {before: _b, step: "step.write-formula"}
	events: [{
		name: _id, call: "commit-formula", steps: ["step.commit-formula"]
		// dotdiw never commits: it answers with the worker's command.
		status: ["blocked"]
		request: {
			if written.found {path: {"$": [written.name, "path"]}}
			if !written.found {path: "release.formula.toml"}
		}
		assert: [{path: ["command"], test: "present"}]
	}]
}
_templates: "step.adopt-repository": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "adopt-repository", request: {prefix: #Prefix}, steps: ["step.adopt-repository"]
		transition: ["transition.repository-unadopted-to-adopted", "transition.tracker-unopened-to-open"]
		assert: [{path: ["created"], value: true}]}]
}
_templates: "step.declare-conventions": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	// Only a repository this case adopted by step has undeclared conventions:
	// a boot's adoption declares them.
	let fresh = (#Last & {before: _b, step: "step.adopt-repository"}).found
	events: [{name: _id, call: "declare-conventions", request: {announce: "init"}, steps: ["step.declare-conventions"]
		if fresh {transition: ["transition.conventions-undeclared-to-declared"], assert: [{path: ["changed"], test: "present"}]}}]
}
_templates: "step.report-what-is-yours-to-commit": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "report-what-is-yours-to-commit", request: {paths: ["AGENTS.md"]}
		steps: ["step.report-what-is-yours-to-commit"]}]
}
_templates: "step.undo-earlier-adoption": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "undo-earlier-adoption", request: {apply: true}, steps: ["step.undo-earlier-adoption"]
		assert: [{path: ["pending"], value: []}]}]
}
_templates: "step.turn-metrics-off": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "turn-metrics-off", steps: ["step.turn-metrics-off"]}]
}
_templates: "step.forward-to-the-tracker": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "forward-to-the-tracker", request: {terminal: false, arguments: ["list", "--all", "--json"]}
		steps: ["step.forward-to-the-tracker"], assert: [{path: ["exitCode"], value: 0}]}]
}
_templates: "step.compare-what-was-read": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = {"$": [_id + "-item", "item", "id"]}
	events: [
		{name: _id + "-item", call: "create-item", request: {title: "Compared item"}},
		{name: _id + "-read", call: "forward-to-the-tracker", request: {terminal: false, arguments: ["show", item, "--json"]}},
		{name: _id, call: "compare-what-was-read", request: {etags: [{"$": [_id + "-read", "items", 0, "etag"]}]}
			steps: ["step.compare-what-was-read"], assert: [{path: ["changed"], value: []}]},
	]
}
_templates: "step.add-message": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [
		{name: _id + "-item", call: "create-item", request: {title: "Discussed item"}},
		{name: _id, call: "add-message", steps: ["step.add-message"]
			request: {id: {"$": [_id + "-item", "item", "id"]}, submissionId: "journey-1", body: "Reviewed"}
			assert: [{path: ["message", "body"], value: "Reviewed"}]},
	]
}
_templates: "step.get-message": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let added = #Last & {before: _b, step: "step.add-message"}
	let post = [if added.found {added.name}, _id + "-post"][0]
	events: list.Concat([
		[if !added.found {name: _id + "-post-item", call: "create-item", request: {title: "Discussed item"}}],
		[if !added.found {name: post, call: "add-message", request: {id: {"$": [_id + "-post-item", "item", "id"]}, submissionId: "journey-1", body: "Reviewed"}}],
		[{
			name: _id, call: "get-message", steps: ["step.get-message"]
			request: {id: {"$": [post + "-item", "item", "id"]}, messageId: {"$": [post, "message", "messageId"]}}
			assert: [{path: ["message", "body"], value: "Reviewed"}]
		}],
	])
}
_templates: "step.list-messages": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let added = #Last & {before: _b, step: "step.add-message"}
	let item = [if added.found {added.name + "-item"}, _id + "-item"][0]
	events: list.Concat([
		[if !added.found {name: item, call: "create-item", request: {title: "Discussed item"}}],
		[{
			name: _id, call: "list-messages", request: {id: {"$": [item, "item", "id"]}}, steps: ["step.list-messages"]
			assert: [{path: ["messages"], test: "count", value: [if added.found {1}, 0][0]}]
		}],
	])
}
_templates: "step.read-new-messages": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = {"$": [_id + "-item", "item", "id"]}
	events: [
		{name: _id + "-item", call: "create-item", request: {title: "Unread item"}},
		{name: _id + "-post", call: "add-message", request: {id: item, submissionId: "journey-unread", body: "Unread"}},
		{name: _id, call: "read-new-messages", request: {id: item}, steps: ["step.read-new-messages"]
			assert: [{path: ["messages"], test: "count", value: 1}, {path: ["messages", 0, "messageId"], from: {"$": [_id + "-post", "message", "messageId"]}}]},
	]
}
_templates: "step.mark-messages-read": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = {"$": [_id + "-item", "item", "id"]}
	events: [
		{name: _id + "-item", call: "create-item", request: {title: "Read item"}},
		{name: _id + "-post", call: "add-message", request: {id: item, submissionId: "journey-read", body: "Read"}},
		{name: _id, call: "mark-messages-read", request: {id: item}, steps: ["step.mark-messages-read"]
			assert: [{path: ["markedCount"], value: 1}, {path: ["messages", 0, "messageId"], from: {"$": [_id + "-post", "message", "messageId"]}}]},
	]
}
_templates: "step.expunge-message": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = {"$": [_id + "-item", "item", "id"]}
	events: [
		{name: _id + "-item", call: "create-item", request: {title: "Expunged item"}},
		{name: _id + "-post", call: "add-message", transition: ["transition.task-message-none-to-posted"]
			request: {id: item, submissionId: "journey-expunged", prefix: "diary:", body: "mood: steady\n"}},
		{name: _id, call: "expunge-message", steps: ["step.expunge-message"]
			transition: ["transition.task-message-posted-to-expunged"]
			request: {id: item, messageId: {"$": [_id + "-post", "message", "messageId"]}}
			assert: [
				{path: ["message", "body"], test: "absent"},
				{path: ["message", "prefix"], value: "diary:"},
				{path: ["message", "submissionId"], value: "journey-expunged"},
				{path: ["message", "expungedAt"], test: "present"},
			]},
	]
}
_templates: "step.index-the-project": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let written = len([for x in before if x.step == "step.write-formula" {x}])
	events: [{name: _id, call: "index-the-project", steps: ["step.index-the-project"]
		assert: [{path: ["formulaCount"], value: _fixtureFormulas + written}]}]
}
_templates: "step.list-formulas": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "list-formulas", request: {json: true}, steps: ["step.list-formulas"]
		assert: [{path: ["formulas"], test: "member", each: ["formulaRef"], value: _release}]}]
}
_templates: "step.show-formula": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "show-formula", request: {ident: _release}, steps: ["step.show-formula"]
		assert: [{path: ["text"], test: "present"}]}]
}
_templates: "step.resolve-formula": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "resolve-formula", request: {ident: _release}, steps: ["step.resolve-formula"]
		assert: [{path: ["formulaRef"], value: _release}]}]
}
_templates: "step.teach-the-conventions": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "teach-the-conventions", steps: ["step.teach-the-conventions"]
		assert: [{path: ["text"], test: "present"}]}]
}

// The tracker door, step by step. The journey's item is the one its create
// step made; a step with no such item before it makes its own.
#JourneyItem: {
	before: [...{step: string, name: string}]
	id: string
	_b:  before
	_id: id
	let made = #Last & {before: _b, step: "step.create-item"}
	found: made.found
	name: [if made.found {made.name}, _id + "-item"][0]
	ref: {"$": [name, "item", "id"]}
	setup: [if !made.found {name: _id + "-item", call: "create-item", request: {title: "Journey item"}}]
}
_templates: "step.open-tracker": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "open-tracker", request: {prefix: #Prefix}, steps: ["step.open-tracker"]}]
}
_templates: "step.describe-tracker": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "describe-tracker", steps: ["step.describe-tracker"]
		assert: [{path: ["info", "name"], test: "present"}]}]
}
_templates: "step.create-item": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "create-item", request: {title: "Journey item", description: "Made through the door"}
		steps: ["step.create-item"], assert: [{path: ["item", "title"], value: "Journey item"}]}]
}
_templates: "step.add-need": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = #JourneyItem & {before: _b, id: _id}
	events: list.Concat([item.setup, [
		{name: _id + "-need", call: "create-item", request: {title: "Journey prerequisite"}},
		{name: _id, call: "add-need", request: {id: item.ref, needs: {"$": [_id + "-need", "item", "id"]}}, steps: ["step.add-need"]},
	]])
}
_templates: "step.pour-steps": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "pour-steps", request: #ChoicePour, steps: ["step.pour-steps"]
		assert: [{path: ["stepIds"], test: "count", value: 3}]}]
}
_templates: "step.close-item": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	// Release the journey item's prerequisite where a step added one.
	let need = #Last & {before: _b, step: "step.add-need"}
	let target = [if need.found {need.name + "-need"}, _id + "-item"][0]
	let closed = {"$": [target, "item", "id"]}
	events: list.Concat([
		[if !need.found {name: target, call: "create-item", request: {title: "Closed item"}}],
		[{name: _id, call: "close-item", request: {id: closed}, steps: ["step.close-item"]
			assert: [{path: ["closedIds"], test: "member", from: closed}]}],
	])
}
_templates: "step.show-item": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = #JourneyItem & {before: _b, id: _id}
	events: list.Concat([item.setup, [{name: _id, call: "show-item", request: {id: item.ref}, steps: ["step.show-item"]
		assert: [{path: ["item", "id"], from: item.ref}]}]])
}
_templates: "step.list-items": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "list-items", request: {scope: "all"}, steps: ["step.list-items"]
		assert: [{path: ["items"], test: "present"}]}]
}
_templates: "step.update-item": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = #JourneyItem & {before: _b, id: _id}
	// The item waits while the prerequisite a step added is open.
	let waiting = item.found && (#Last & {before: _b, step: "step.add-need"}).found && !(#Last & {before: _b, step: "step.close-item"}).found
	events: list.Concat([item.setup, [{
		name: _id, call: "update-item", request: {id: item.ref, status: "in_progress"}, steps: ["step.update-item"]
		if waiting {status: #Refused}
		if !waiting {assert: [{path: ["item", "status"], value: "in_progress"}]}
	}]])
}
_templates: "step.ready-items": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let poured = #Last & {before: _b, step: "step.pour-steps"}
	let chosen = (#Last & {before: _b, step: "step.record-choice"}).found
	events: [{
		name: _id, call: "ready-items", steps: ["step.ready-items"]
		if poured.found && !chosen {
			assert: [{path: ["items"], test: "member", each: ["id"], from: {"$": [poured.name, "stepIds", 0]}}]
		}
	}]
}
_templates: "step.record-values": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = #JourneyItem & {before: _b, id: _id}
	events: list.Concat([item.setup, [{name: _id, call: "record-values", steps: ["step.record-values"]
		request: {id: item.ref, values: [{label: "result", text: "v1"}]}}]])
}
_templates: "step.record-choice": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let poured = #Last & {before: _b, step: "step.pour-steps"}
	let pour = [if poured.found {poured.name}, _id + "-pour"][0]
	let run = {"$": [pour, "rootId"]}
	events: list.Concat([
		[if !poured.found {name: pour, call: "pour-steps", request: #ChoicePour}],
		[
			{name: _id + "-prepared", call: "close-item", request: {id: {"$": [pour, "stepIds", 0]}}},
			{name: _id + "-read", call: "record-the-choice", request: {id: run}
				assert: [{path: ["run", "choice", "prerequisitesMet"], value: true}]},
			{name: _id, call: "record-choice", steps: ["step.record-choice"]
				request: {id: run, outcome: "send", basis: {"$": [_id + "-read", "run", "choice", "basis"]}}},
			{name: _id + "-chosen", call: "record-the-choice", request: {id: run}
				assert: [{path: ["run", "choice", "outcome"], value: "send"}]},
		],
	])
}
_templates: "step.record-pick": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let gate = {"$": [_id + "-pour", "stepIds", 0]}
	events: [
		{name: _id + "-pour", call: "pour-steps", request: #PickPour},
		{name: _id + "-view", call: "record-the-pick", request: {id: gate}, assert: [{path: ["pick", "eligible"], value: true}]},
		// Undetermined is the report every tracker must take; a terminal
		// report may be refused where native history cannot be verified.
		{name: _id, call: "record-pick", steps: ["step.record-pick"]
			request: {id: gate, result: "undetermined", basis: {"$": [_id + "-view", "pick", "basis"]}}},
	]
}
_templates: "step.write-item-message": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = #JourneyItem & {before: _b, id: _id}
	events: list.Concat([item.setup, [{name: _id, call: "write-item-message", steps: ["step.write-item-message"]
		request: {id: item.ref, submissionId: "journey-note", body: "Journey note"}
		assert: [{path: ["message", "body"], value: "Journey note"}]}]])
}
_templates: "step.read-item-messages": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = #JourneyItem & {before: _b, id: _id}
	// What the read returns depends on the order: the notes a step wrote on
	// this item before it.
	let notes = [if item.found for x in before if x.step == "step.write-item-message" {x}]
	events: list.Concat([item.setup, [{name: _id, call: "read-item-messages", request: {id: item.ref}
		steps: ["step.read-item-messages"], assert: [{path: ["messages"], test: "count", value: len(notes)}]}]])
}
_templates: "step.expunge-item-message": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let item = {"$": [_id + "-item", "item", "id"]}
	events: [
		{name: _id + "-item", call: "create-item", request: {title: "Expunged note item"}},
		// Where the tracker's own history keeps every unprefixed message, the
		// note expunged is a prefixed one, which that history never held.
		{name: _id + "-note", call: "write-item-message", transition: ["transition.task-message-none-to-posted"]
			request: {
				id: item, submissionId: "journey-expunged-note", body: "Expunged note"
				if profile.historyKeepsDiscussion {prefix: "journey:"}
			}},
		{name: _id, call: "expunge-item-message", steps: ["step.expunge-item-message"]
			transition: ["transition.task-message-posted-to-expunged"]
			request: {id: item, messageId: {"$": [_id + "-note", "message", "messageId"]}}
			assert: [
				{path: ["message", "body"], test: "absent"},
				{path: ["message", "author"], test: "absent"},
				{path: ["message", "submissionId"], value: "journey-expunged-note"},
			]},
	]
}
_templates: "step.list-trackers": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "list-trackers", steps: ["step.list-trackers"]
		assert: [{path: ["trackers"], test: "member", each: ["name"], value: profile.tracker}]}]
}
_templates: "step.use-tracker": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "use-tracker", request: {name: profile.tracker}, steps: ["step.use-tracker"]
		transition: ["transition.tracker-adapter-registered-to-chosen"], assert: [{path: ["name"], value: profile.tracker}]}]
}
_templates: "step.check-tracker": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "check-tracker", request: {name: profile.tracker}, steps: ["step.check-tracker"]
		assert: [{path: ["passed"], value: true}]}]
}
_templates: "step.migrate-workspace": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [
		{name: _id + "-item", call: "create-item", request: {title: "Moved item"}},
		{name: _id, call: "migrate-workspace", request: {fromTracker: profile.tracker, toTracker: profile.adversary}
			steps: ["step.migrate-workspace"], assert: [{path: ["moved"], value: 1}]},
	]
}
_templates: "step.write-tracker": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "write-tracker", request: {name: "journey-adapter-\(_id)", directory: #RootPath}
		steps: ["step.write-tracker"], assert: [{path: ["path"], test: "present"}]}]
}

#Provider: {
	before: [...{step: string, name: string}]
	id: string
	_b:  before
	_id: id
	let registered = #Last & {before: _b, step: "step.register-provider"}
	name: "journeyprovider"
	setup: [if !registered.found {name: _id + "-register", call: "register-provider", request: {name: "journeyprovider", module: "directory", location: #RootPath}}]
}
_templates: "step.register-provider": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	events: [{name: _id, call: "register-provider", request: {name: "journeyprovider", module: "directory", location: #RootPath}
		steps: ["step.register-provider"], transition: ["transition.provider-eligible-to-registered"]}]
}
_templates: "step.describe-provider": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let p = #Provider & {before: _b, id: _id}
	events: list.Concat([p.setup, [{name: _id, call: "describe-provider", request: {name: p.name}, steps: ["step.describe-provider"]
		assert: [{path: ["provider", "name"], value: p.name}]}]])
}
_templates: "step.list-provider-formulas": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let p = #Provider & {before: _b, id: _id}
	events: list.Concat([p.setup, [{name: _id, call: "list-provider-formulas", request: {name: p.name}, steps: ["step.list-provider-formulas"]
		assert: [{path: ["formulas"], test: "present"}]}]])
}
_templates: "step.show-provider-formula": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let p = #Provider & {before: _b, id: _id}
	events: list.Concat([p.setup, [{name: _id, call: "show-provider-formula", request: {name: p.name, ident: _release}
		steps: ["step.show-provider-formula"], assert: [{path: ["formula", "steps"], test: "count", value: 2}]}]])
}
_templates: "step.remove-provider": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let p = #Provider & {before: _b, id: _id}
	events: list.Concat([p.setup, [{name: _id, call: "remove-provider", request: {name: p.name}, steps: ["step.remove-provider"]
		transition: ["transition.provider-registered-to-eligible"]}]])
}
_templates: "step.record-claim": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let run = #PourRun & {id: _id + "-run"}
	events: list.Concat([run.events, [{name: _id, call: "record-claim", steps: ["step.record-claim"]
		request: {id: {"$": [_id + "-run", "stepRefs", 0]}, values: [{label: "result", text: "v1"}]}}]])
}
_templates: "step.read-run": {
	id: string
	before: [...{step: string, name: string}]
	_b:  before
	_id: id
	let claimed = #Last & {before: _b, step: "step.record-claim"}
	let run = [if claimed.found {claimed.name + "-run"}, _id + "-run"][0]
	events: list.Concat([
		[if !claimed.found for e in (#PourRun & {id: run}).events {e}],
		[{name: _id, call: "read-run", request: {id: {"$": [run, "moleculeRef"]}}, steps: ["step.read-run"]
			assert: [{path: ["run"], test: "present"}]}],
	])
}

// The events that take a sequence of steps, each named after its step (a
// step taken again is numbered).
#Steps: {
	path: [...string]
	let p = path
	let names = [for i, s in p {
		let short = strings.TrimPrefix(s, "step.")
		let earlier = len([for j, t in p if j < i if t == s {t}])
		[if earlier == 0 {short}, "\(short)-\(earlier+1)"][0]
	}]
	events: list.Concat([for i, s in p if unrealizable[s] == _|_ {
		let prior = [for j, t in p if j < i if unrealizable[t] == _|_ {step: t, name: names[j]}]
		(_templates[s] & {id: names[i], before: prior}).events
	}])
}

// A run the start of the journey poured, closed as its witness log can show:
// the early close of the run is refused, then each step's close is logged and
// the last one closes the run.
_finishRun: [
	{name: "close-early", call: "forward-to-the-tracker", status: #Refused
		request: {terminal: false, arguments: ["close", {"$": ["pour-procedure", "moleculeRef"]}]}
		assert: [{path: ["closedRefs"], value: []}]},
	{name: "close-prepare", call: "forward-to-the-tracker", cesc: ["step_closed"]
		request: {terminal: false, arguments: ["close", {"$": ["pour-procedure", "stepRefs", 0]}]}},
	{name: "close-ship", call: "forward-to-the-tracker", cesc: ["step_closed", "completed"]
		transition: ["transition.molecule-poured-to-complete", "transition.work-procedure-poured-to-done"]
		request: {terminal: false, arguments: ["close", {"$": ["pour-procedure", "stepRefs", 1]}]}
		assert: [{path: ["closedRefs"], test: "member", from: {"$": ["pour-procedure", "moleculeRef"]}}]},
]
_releaseStories: ["trace.release-found-its-procedure", "trace.recorded-run-found-its-procedure"]

// A path that adopts the repository by step starts in a bare checkout.
#Start: {
	path: [...string]
	events: [if !list.Contains(path, "step.adopt-repository") for e in #Boot {e}]
}

// A path that needs what the tracker declares it lacks still runs its other
// steps, which witness their own transitions; the path itself cannot be
// realized, and profileAcknowledged counts it out of profile.
#InProfile: {
	path: [...string]
	let missing = [for capability, needed in _needs if !profile[capability] for s in path if list.Contains(needed, s) {s}]
	kept: [for s in path if !list.Contains(missing, s) {s}]
}

cases: {
	for jid, j in journeyPaths for i, p in j.paths {
		let short = strings.TrimPrefix(jid, "journey.")
		let label = [if len(j.paths) == 1 {"journey-\(short)"}, "journey-\(short)-\(i)"][0]
		let finishes = jid == "journey.start-named-work"
		let kept = (#InProfile & {path: p}).kept
		if len(kept) > 0 {
			"\(label)": {
				events: list.Concat([(#Start & {path: kept}).events, (#Steps & {path: kept}).events, [if finishes for e in _finishRun {e}]])
				story: reproduces: [if finishes for x in _releaseStories {x}]
			}
		}
	}
	for tid, t in tracePaths {
		let p = list.FlattenN(t.order, 1)
		let finishes = list.Contains(_releaseStories, tid)
		let kept = (#InProfile & {path: p}).kept
		if len(kept) > 0 {
			"trace-\(strings.TrimPrefix(tid, "trace."))": {
				events: list.Concat([(#Start & {path: kept}).events, (#Steps & {path: kept}).events, [if finishes for e in _finishRun {e}]])
				story: reproduces: [if finishes for x in _releaseStories {x}]
			}
		}
	}
}

// The stories of the event-structure contract the door can be made to tell.
cases: "story-nothing-surfaced": {
	events: list.Concat([#Boot, [
		{name: "named", call: "name-the-work", request: {title: "Water the office plants"}, cesc: ["named"]},
		{name: "matched", call: "match-formulas", request: {title: "Water the office plants", workRef: {"$": ["named", "workRef"]}}
			cesc: ["silent"], assert: [{path: ["surfaced"], value: []}]},
	]])
	story: {}
}
cases: "story-procedure-poured-unnamed": {
	events: list.Concat([#Boot, [
		{name: "poured", call: "pour-procedure", request: {ident: _release}, cesc: ["poured"], transition: ["transition.molecule-none-to-poured"]},
		{name: "close-prepare", call: "forward-to-the-tracker", cesc: ["step_closed"]
			request: {terminal: false, arguments: ["close", {"$": ["poured", "stepRefs", 0]}]}},
		{name: "close-ship", call: "forward-to-the-tracker", cesc: ["step_closed", "completed"]
			request: {terminal: false, arguments: ["close", {"$": ["poured", "stepRefs", 1]}]}},
	]])
	story: {
		outcome:    "invalid"
		reproduces: ["antitrace.procedure-poured-unnamed"]
		rejects: ["antitrace.procedure-poured-unnamed", "lifecycle.work:intended->procedure-poured"]
	}
}
cases: "story-poured-what-never-surfaced": {
	let nestedOnly = "Exercise a nested formula"
	events: list.Concat([#Boot, [
		{name: "named", call: "name-the-work", request: {title: nestedOnly}, cesc: ["named"]},
		{name: "matched", call: "match-formulas", request: {title: nestedOnly, workRef: {"$": ["named", "workRef"]}}, cesc: ["surfaced"]
			assert: [{path: ["surfaced"], test: "nonmember", each: ["formulaRef"], value: _release}]},
		{name: "poured", call: "pour-procedure", request: {ident: _release, workRef: {"$": ["named", "workRef"]}}, cesc: ["poured"]},
	]])
	story: {
		outcome:    "invalid"
		reproduces: ["antitrace.poured-what-never-surfaced"]
		rejects: ["antitrace.poured-what-never-surfaced"]
	}
}
cases: "story-create-both-surfaced-and-silent": {
	events: list.Concat([#Boot, [
		{name: "named", call: "name-the-work", request: {title: _title}, cesc: ["named"]},
		{name: "matched", call: "match-formulas", request: {title: _title, workRef: {"$": ["named", "workRef"]}}, cesc: ["surfaced"]},
		{name: "unmatched", call: "match-formulas", request: {title: "Water the office plants", workRef: {"$": ["named", "workRef"]}}, cesc: ["silent"]},
	]])
	story: {
		outcome:    "conflicted"
		reproduces: ["antitrace.create-both-surfaced-and-silent"]
		rejects: ["antitrace.create-both-surfaced-and-silent"]
	}
}
cases: "story-run-closed-with-a-step-unclosed": {
	let run = #PourRun & {id: "poured"}
	events: list.Concat([#Boot, run.events, [
		// A close through the tracker door leaves no witness, so the log
		// cannot vouch for every step when the run closes.
		{name: "unwitnessed-close", call: "close-item", request: {id: {"$": ["poured", "stepRefs", 0]}}},
		{name: "witnessed-close", call: "forward-to-the-tracker", cesc: ["step_closed", "closed_early"]
			request: {terminal: false, arguments: ["close", {"$": ["poured", "stepRefs", 1]}]}
			assert: [{path: ["closedRefs"], test: "member", from: {"$": ["poured", "moleculeRef"]}}]},
	]])
	story: {
		outcome:    "incomplete"
		reproduces: ["antitrace.run-closed-with-a-step-unclosed"]
	}
}
