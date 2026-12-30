package tck

import (
	"list"
	"strings"
)

// Prefixed messages, expunged messages and named runs: what the tracker
// takes, what it refuses, and what two workers asking at the same moment are
// answered. The text under a prefix is a nonempty YAML document, which the
// tracker keeps exactly as it was written, line endings included.

_diary:     "mood: steady\ndone:\n  - expunge a note\n"
_diaryNext: "mood: done\n"
_log:       "event: started\r\nby: tck\r\n"
// A prefix is given back exactly as it was written: no case is folded, and
// Diary.v2: is not diary:.
_cased: "Diary.v2:"
_secondBoot: {name: "adopt-second", call: "adopt-a-repository", worker: "second", request: {prefix: {"$": ["context", "prefix"]}}}
_raced: ["completed", "blocked", "failed"]

if profile.messages {
	cases: "message-prefixes": {
		let task = {"$": ["task", "item", "id"]}
		let first = {"$": ["diary-1", "message", "messageId"]}
		events: list.Concat([#Boot, [
			{name: "task", call: "create-item", request: {title: "Prefixed discussion"}},
			{name: "read-before", call: "forward-to-the-tracker", request: {terminal: false, arguments: ["show", task, "--json"]}},
			{name: "plain", call: "add-message", request: {id: task, submissionId: "plain-1", body: "Reviewed"}},
			{name: "diary-1", call: "add-message", steps: ["step.add-message"], transition: ["transition.task-message-none-to-posted"]
				request: {id: task, submissionId: "diary-1", prefix: "diary:", body: _diary}
				assert: [{path: ["message", "prefix"], value: "diary:"}, {path: ["message", "body"], value: _diary}]},
			{name: "log-1", call: "add-message", request: {id: task, submissionId: "log-1", prefix: "log:", body: _log}
				assert: [{path: ["message", "body"], value: _log}]},
			{name: "diary-2", call: "write-item-message", steps: ["step.write-item-message"]
				request: {id: task, submissionId: "diary-2", prefix: "diary:", body: _diaryNext}
				assert: [{path: ["message", "prefix"], value: "diary:"}]},
			{name: "cased", call: "add-message", request: {id: task, submissionId: "cased-1", prefix: _cased, body: _diaryNext}
				assert: [{path: ["message", "prefix"], value: _cased}]},
			// Announced to nobody: no unread list, no history of the task.
			{name: "unread", call: "read-new-messages", request: {id: task}, steps: ["step.read-new-messages"], assert: [
				{path: ["messages"], test: "count", value: 1},
				{path: ["messages", 0, "messageId"], from: {"$": ["plain", "message", "messageId"]}},
			]},
			{name: "workspace-unread", call: "read-new-messages", request: {}
				assert: [{path: ["messages"], test: "count", value: 1}]},
			{name: "history", call: "list-messages", request: {id: task}, steps: ["step.list-messages"]
				assert: [{path: ["messages"], test: "count", value: 1}]},
			{name: "native-history", call: "read-item-messages", request: {id: task}, steps: ["step.read-item-messages"]
				assert: [{path: ["messages"], test: "count", value: 1}]},
			// Unless its prefix is asked for: in the order recorded, as written.
			{name: "diaries", call: "list-messages", request: {id: task, prefix: "diary:"}, assert: [
				{path: ["messages"], test: "count", value: 2},
				{path: ["messages", 0, "messageId"], from: first},
				{path: ["messages", 0, "body"], value: _diary},
				{path: ["messages", 1, "body"], value: _diaryNext},
			]},
			{name: "diary-page", call: "list-messages", request: {id: task, prefix: "diary:", limit: 1}, assert: [
				{path: ["messages"], test: "count", value: 1},
				{path: ["messages", 0, "messageId"], from: first},
			]},
			{name: "diary-next-page", call: "list-messages"
				request: {id: task, prefix: "diary:", cursor: {"$": ["diary-page", "nextCursor"]}}, assert: [
					{path: ["messages"], test: "count", value: 1},
					{path: ["messages", 0, "messageId"], from: {"$": ["diary-2", "message", "messageId"]}},
				]},
			{name: "cased-read", call: "list-messages", request: {id: task, prefix: _cased}, assert: [
				{path: ["messages"], test: "count", value: 1},
				{path: ["messages", 0, "prefix"], value: _cased},
				{path: ["messages", 0, "messageId"], from: {"$": ["cased", "message", "messageId"]}},
			]},
			{name: "plain-by-id", call: "get-message", request: {id: task, messageId: {"$": ["plain", "message", "messageId"]}}
				assert: [{path: ["message", "prefix"], test: "absent"}, {path: ["message", "body"], value: "Reviewed"}]},
			{name: "logs", call: "read-item-messages", request: {id: task, prefix: "log:"}, assert: [
				{path: ["messages"], test: "count", value: 1},
				{path: ["messages", 0, "body"], value: _log},
			]},
			{name: "by-id", call: "get-message", request: {id: task, messageId: first}, steps: ["step.get-message"]
				assert: [{path: ["message", "prefix"], value: "diary:"}, {path: ["message", "body"], value: _diary}]},
			// Posting and reading them changed nothing on the task.
			{name: "unchanged", call: "compare-what-was-read", request: {etags: [{"$": ["read-before", "items", 0, "etag"]}]}
				assert: [{path: ["changed"], value: []}]},
		]])
	}

	cases: "message-taken-in-silence": {
		let task = {"$": ["task", "item", "id"]}
		let posted = {"$": ["post", "message", "messageId"]}
		events: list.Concat([#Boot, [
			{name: "task", call: "create-item", request: {title: "Submitted discussion"}},
			{name: "post", call: "add-message", request: {id: task, submissionId: "same-1", prefix: "diary:", body: _diary}},
			{name: "replay", call: "add-message", request: {id: task, submissionId: "same-1", prefix: "diary:", body: _diary}
				assert: [{path: ["message", "messageId"], from: posted}]},
			{name: "other-prefix", call: "add-message", request: {id: task, submissionId: "same-1", prefix: "log:", body: _diary}
				status: #Refused, reasons: ["submission-conflict"], rejects: ["antitrace.message-taken-in-silence"]},
			{name: "other-case", call: "add-message", request: {id: task, submissionId: "same-1", prefix: "Diary:", body: _diary}
				status: #Refused, reasons: ["submission-conflict"]},
			{name: "no-prefix", call: "write-item-message", request: {id: task, submissionId: "same-1", body: _diary}
				status: #Refused, reasons: ["submission-conflict"]},
			{name: "other-text", call: "add-message", request: {id: task, submissionId: "same-1", prefix: "diary:", body: _diaryNext}
				status: #Refused, reasons: ["submission-conflict"]},
			{name: "word-alone", call: "add-message", request: {id: task, submissionId: "bad-1", prefix: "diary", body: _diary}
				status: #Refused, reasons: ["invalid-message"]},
			{name: "spaced", call: "list-messages", request: {id: task, prefix: "my diary:"}
				status: #Refused, reasons: ["invalid-message"]},
			{name: "still-one", call: "list-messages", request: {id: task, prefix: "diary:"}, assert: [
				{path: ["messages"], test: "count", value: 1},
				{path: ["messages", 0, "body"], value: _diary},
			]},
		]])
	}

	cases: "message-expunged": {
		let task = {"$": ["task", "item", "id"]}
		let posted = {"$": ["post", "message", "messageId"]}
		let plain = {"$": ["plain", "message", "messageId"]}
		let mark = {"$": ["expunge", "message"]}
		events: list.Concat([#Boot, [
			{name: "task", call: "create-item", request: {title: "Expunged discussion"}},
			{name: "read-before", call: "forward-to-the-tracker", request: {terminal: false, arguments: ["show", task, "--json"]}},
			{name: "post", call: "add-message", transition: ["transition.task-message-none-to-posted"]
				request: {id: task, submissionId: "expunged-1", prefix: _cased, body: _diary}},
			{name: "after", call: "add-message", request: {id: task, submissionId: "kept-1", prefix: _cased, body: _diaryNext}},
			{name: "expunge", call: "expunge-message", request: {id: task, messageId: posted}
				steps: ["step.expunge-message"], transition: ["transition.task-message-posted-to-expunged"], assert: [
					{path: ["message", "messageId"], from: posted},
					{path: ["message", "body"], test: "absent"},
					{path: ["message", "author"], test: "absent"},
					{path: ["message", "prefix"], value: _cased},
					{path: ["message", "submissionId"], value: "expunged-1"},
					{path: ["message", "createdAt"], from: {"$": ["post", "message", "createdAt"]}},
					{path: ["message", "expungedAt"], test: "present"},
					{path: ["message", "expungedBy", "name"], test: "present"},
				]},
			// A look-up shows the mark, in the message's place.
			{name: "look-up", call: "get-message", request: {id: task, messageId: posted}
				assert: [{path: ["message"], from: mark}]},
			{name: "in-place", call: "list-messages", request: {id: task, prefix: _cased}, assert: [
				{path: ["messages"], test: "count", value: 2},
				{path: ["messages", 0], from: mark},
				{path: ["messages", 1, "body"], value: _diaryNext},
			]},
			{name: "again", call: "expunge-message", request: {id: task, messageId: posted}
				assert: [{path: ["message"], from: mark}]},
			// The submission stays taken.
			{name: "retaken", call: "add-message", request: {id: task, submissionId: "expunged-1", prefix: _cased, body: _diary}
				status: #Refused, reasons: ["submission-conflict"]
				rejects: ["antitrace.expunged-submission-taken-again", "lifecycle.task-message:expunged->posted"]},
			{name: "plain", call: "add-message", request: {id: task, submissionId: "plain-1", body: "Reviewed"}},
			{name: "unread-before", call: "read-new-messages", request: {id: task}
				assert: [{path: ["messages"], test: "count", value: 1}]},
		], [if !profile.historyKeepsDiscussion for e in [
			// An unprefixed message expunged is no longer unread, and its mark
			// stands in the task's history.
			{name: "native-expunge", call: "expunge-item-message", request: {id: task, messageId: plain}
				steps: ["step.expunge-item-message"], transition: ["transition.task-message-posted-to-expunged"]
				assert: [
					{path: ["message", "body"], test: "absent"},
					{path: ["message", "prefix"], test: "absent"},
					{path: ["message", "submissionId"], value: "plain-1"},
				]},
			{name: "unread-after", call: "read-new-messages", request: {id: task}
				assert: [{path: ["messages"], test: "count", value: 0}]},
			{name: "history", call: "list-messages", request: {id: task}, assert: [
				{path: ["messages"], test: "count", value: 1},
				{path: ["messages", 0, "body"], test: "absent"},
				{path: ["messages", 0, "messageId"], from: plain},
			]},
		] {e}], [if profile.historyKeepsDiscussion for e in [
			// Where the tracker's own history keeps every unprefixed message,
			// expunging one is refused, and nothing changes: it is still
			// unread, and whole in the task's history. A prefixed message,
			// kept out of that history, is still expunged natively.
			{name: "plain-kept", call: "expunge-item-message", request: {id: task, messageId: plain}
				status: #Refused, reasons: ["unsupported"]},
			{name: "unread-after", call: "read-new-messages", request: {id: task}
				assert: [{path: ["messages"], test: "count", value: 1}]},
			{name: "history", call: "list-messages", request: {id: task}, assert: [
				{path: ["messages"], test: "count", value: 1},
				{path: ["messages", 0, "body"], value: "Reviewed"},
				{path: ["messages", 0, "messageId"], from: plain},
			]},
			{name: "native-post", call: "add-message", request: {id: task, submissionId: "native-1", prefix: _cased, body: _diaryNext}},
			{name: "native-expunge", call: "expunge-item-message", request: {id: task, messageId: {"$": ["native-post", "message", "messageId"]}}
				steps: ["step.expunge-item-message"], transition: ["transition.task-message-posted-to-expunged"]
				assert: [
					{path: ["message", "body"], test: "absent"},
					{path: ["message", "prefix"], value: _cased},
					{path: ["message", "submissionId"], value: "native-1"},
				]},
		] {e}], [
			{name: "missing", call: "expunge-message", request: {id: task, messageId: "absent"}
				status: #Refused, reasons: ["message-not-found"]},
			{name: "native-missing", call: "expunge-item-message", request: {id: task, messageId: "absent"}
				status: #Refused, reasons: ["message-not-found"]},
			{name: "unchanged", call: "compare-what-was-read", request: {etags: [{"$": ["read-before", "items", 0, "etag"]}]}
				assert: [{path: ["changed"], value: []}]},
		]])
	}

	// A tracker with messages says how much of a text it takes whole, takes
	// that much exactly, and refuses one byte more.
	cases: "message-whole-or-refused": {
		let task = {"$": ["task", "item", "id"]}
		let whole = strings.Repeat("a", profile.messageBytes)
		events: list.Concat([#Boot, [
			{name: "task", call: "create-item", request: {title: "Long discussion"}},
			{name: "limit", call: "describe-tracker", assert: [{path: ["info", "messageBytes"], test: "present"}]},
		], [if profile.messageBytes > 0 for e in [
			{name: "whole", call: "add-message", request: {id: task, submissionId: "whole-1", body: whole}
				assert: [{path: ["message", "body"], value: whole}]},
			{name: "too-long", call: "add-message", request: {id: task, submissionId: "long-1", body: whole + "a"}
				status: #Refused, reasons: ["invalid-message"]},
			{name: "too-long-native", call: "write-item-message", request: {id: task, submissionId: "long-2", body: whole + "a"}
				status: #Refused, reasons: ["invalid-message"]},
			{name: "only-whole", call: "list-messages", request: {id: task}
				assert: [{path: ["messages"], test: "count", value: 1}]},
		] {e}]])
	}

	// Two workers post under one submission at the same moment: with two
	// texts one is taken and the other refused; with one text both are
	// answered the one message.
	cases: "two-workers-one-submission": {
		let task = {"$": ["task", "item", "id"]}
		events: list.Concat([#Boot, [
			_secondBoot,
			{name: "task", call: "create-item", request: {title: "Raced discussion"}},
			{name: "first-other", call: "add-message", race: "others", status: _raced
				request: {id: task, submissionId: "raced-1", prefix: "log:", body: "by: first\n"}},
			{name: "second-other", call: "add-message", race: "others", worker: "second", status: _raced
				request: {id: task, submissionId: "raced-1", prefix: "log:", body: "by: second\n"}},
			{name: "first-same", call: "add-message", race: "same", status: _raced
				request: {id: task, submissionId: "raced-2", prefix: "log:", body: "by: both\n"}},
			{name: "second-same", call: "add-message", race: "same", worker: "second", status: _raced
				request: {id: task, submissionId: "raced-2", prefix: "log:", body: "by: both\n"}},
			{name: "first-prefix", call: "add-message", race: "prefixes", status: _raced
				request: {id: task, submissionId: "raced-3", prefix: "log:", body: "by: both\n"}},
			{name: "second-prefix", call: "add-message", race: "prefixes", worker: "second", status: _raced
				request: {id: task, submissionId: "raced-3", prefix: "diary:", body: "by: both\n"}},
			{name: "raced", call: "list-messages", request: {id: task, prefix: "log:"}
				assert: [{path: ["messages"], test: "member", each: ["body"], value: "by: both\n"}]},
		]])
		races: [
			{events: ["first-other", "second-other"], completed: 1, refusedWith: ["submission-conflict"]},
			{events: ["first-same", "second-same"], completed: 2, same: [["message", "messageId"], ["message", "body"]]},
			{events: ["first-prefix", "second-prefix"], completed: 1, refusedWith: ["submission-conflict"]},
		]
	}
}

// One run for one name.
cases: "named-pours": {
	let work = {"$": ["work", "workRef"]}
	let surfaced = {"$": ["match", "pourRef"]}
	let twoSteps = [{id: "one", title: "One"}, {id: "two", title: "Two", needs: ["one"]}]
	events: list.Concat([#Boot, [
		{name: "work", call: "name-the-work", request: {title: _title}, cesc: ["named"]},
		{name: "match", call: "match-formulas", request: {title: _title, workRef: work}, cesc: ["surfaced"]},
		{name: "pour", call: "pour-procedure", request: {ident: surfaced, workRef: work, name: "release-1"}
			cesc: ["poured"], assert: [{path: ["reused"], test: "absent"}, {path: ["stepRefs"], test: "count", value: 2}]},
		// Asked again: the run its name holds, nothing poured, nothing logged.
		{name: "again", call: "pour-procedure", request: {ident: surfaced, workRef: work, name: "release-1"}
			cesc: [], assert: [
				{path: ["reused"], value: true},
				{path: ["moleculeRef"], from: {"$": ["pour", "moleculeRef"]}},
				{path: ["stepRefs"], from: {"$": ["pour", "stepRefs"]}},
			]},
		{name: "other", call: "pour-procedure", request: {ident: "mol-tck-nested", name: "release-1"}
			status: #Refused, reasons: ["name-conflict"], rejects: ["antitrace.named-pour-taken-in-silence"], cesc: []},
		{name: "spaced", call: "pour-procedure", request: {ident: surfaced, name: "release 1"}
			status: #Refused, reasons: ["invalid-name"], cesc: []},
		{name: "steps", call: "pour-steps", request: {formulaRef: "mol-named", title: "Named", steps: twoSteps, name: "steps-1"}
			steps: ["step.pour-steps"], assert: [{path: ["stepIds"], test: "count", value: 2}]},
		{name: "steps-again", call: "pour-steps", request: {formulaRef: "mol-named", title: "Named", steps: twoSteps, name: "steps-1"}
			assert: [
				{path: ["reused"], value: true},
				{path: ["rootId"], from: {"$": ["steps", "rootId"]}},
				{path: ["stepIds"], from: {"$": ["steps", "stepIds"]}},
			]},
		{name: "steps-other", call: "pour-steps", request: {formulaRef: "mol-named", title: "Renamed", steps: twoSteps, name: "steps-1"}
			status: #Refused, reasons: ["name-conflict"]},
		{name: "steps-spaced", call: "pour-steps", request: {formulaRef: "mol-named", title: "Named", steps: twoSteps, name: "steps 1"}
			status: #Refused, reasons: ["invalid-name"]},
	]])
}

// Two workers pour under one name at the same moment: with two pours one run
// is made and the other refused; with one pour both are answered the run.
cases: "two-workers-one-name": {
	let twoSteps = [{id: "one", title: "One"}, {id: "two", title: "Two", needs: ["one"]}]
	events: list.Concat([#Boot, [
		_secondBoot,
		{name: "first-other", call: "pour-steps", race: "others", status: _raced
			request: {formulaRef: "mol-raced", title: "Raced", steps: twoSteps, name: "raced-1"}},
		{name: "second-other", call: "pour-steps", race: "others", worker: "second", status: _raced
			request: {formulaRef: "mol-raced", title: "Raced again", steps: twoSteps, name: "raced-1"}},
		{name: "first-same", call: "pour-procedure", race: "same", status: _raced
			request: {ident: _release, name: "raced-2"}},
		{name: "second-same", call: "pour-procedure", race: "same", worker: "second", status: _raced
			request: {ident: _release, name: "raced-2"}},
	]])
	races: [
		{events: ["first-other", "second-other"], completed: 1, refusedWith: ["name-conflict"]},
		{events: ["first-same", "second-same"], completed: 2, same: [["moleculeRef"], ["stepRefs"]]},
	]
}
