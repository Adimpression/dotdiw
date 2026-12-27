package tck

import "list"

#ChoicePour: {
	formulaRef: "mol-tck-branch"
	title:      "Choice run"
	choice: {options: ["send", "hold"], needs: ["prepare"], chooser: "human"}
	steps: [
		{id: "prepare", title: "Prepare"},
		{id: "send", title: "Send", whenChoice: "send"},
		{id: "hold", title: "Hold", whenChoice: "hold"},
	]
}
#PickPour: {
	formulaRef: "mol-tck-pick"
	title:      "Pick run"
	steps: [
		{id: "check", title: "Is the run applicable?", pick: "Is the run applicable?", pickAfter: [], pickOrdinal: 0},
		{id: "ship", title: "Ship", needs: ["check"]},
	]
}

if profile.choices {
	cases: {
		for branch in ["send", "hold"] {
			let run = {"$": ["poured", "rootId"]}
			let preparation = {"$": ["poured", "stepIds", 0]}
			let selected = {
				if branch == "send" {"$": ["poured", "stepIds", 1]}
				if branch == "hold" {"$": ["poured", "stepIds", 2]}
			}
			let excluded = {
				if branch == "send" {"$": ["poured", "stepIds", 2]}
				if branch == "hold" {"$": ["poured", "stepIds", 1]}
			}
			"choice-\(branch)": {
				events: list.Concat([#Boot, [
					{name: "poured", call: "pour-steps", request: #ChoicePour},
					{name: "before", call: "record-the-choice", request: {id: run}
						assert: [{path: ["run", "choice", "prerequisitesMet"], value: false}]},
					{name: "early", call: "record-choice", request: {
						id: run, outcome: branch, basis: {"$": ["before", "run", "choice", "basis"]}
					}, status: #Refused, reasons: ["choice-waiting"]},
					{name: "blocked-ready", call: "ready-items", assert: [
						{path: ["items"], each: ["id"], test: "nonmember", from: selected},
					]},
					{name: "close-preparation", call: "close-item", request: {id: preparation}},
					{name: "original", call: "record-the-choice", request: {id: run}
						assert: [{path: ["run", "choice", "prerequisitesMet"], value: true}]},
					{name: "reopen-preparation", call: "update-item", request: {id: preparation, status: "open"}},
					{name: "confirm-preparation", call: "close-item", request: {id: preparation}},
					{name: "current", call: "record-the-choice", request: {id: run}
						assert: [{path: ["run", "choice", "basis"], test: "different"
							from: {"$": ["original", "run", "choice", "basis"]}}]},
					{name: "stale", call: "record-choice", request: {
						id: run, outcome: branch, basis: {"$": ["original", "run", "choice", "basis"]}
					}, status: #Refused, reasons: ["changed-since-read"]},
					{name: "select", call: "record-the-choice", request: {
						id: run, outcome: branch, basis: {"$": ["current", "run", "choice", "basis"]}
					}, assert: [{path: ["run", "choice", "outcome"], value: branch}]},
					{name: "chosen-ready", call: "ready-items", assert: [
						{path: ["items"], each: ["id"], test: "member", from: selected},
						{path: ["items"], each: ["id"], test: "nonmember", from: excluded},
					]},
					{name: "refuse-excluded", call: "close-item", request: {id: excluded}, status: #Refused},
					{name: "close-selected", call: "close-item", request: {id: selected}},
					{name: "settle", call: "close-item", request: {id: run}},
					{name: "unselected", call: "show-item", request: {id: excluded}, assert: [{path: ["item", "status"], value: "open"}]},
					{name: "reread", call: "record-the-choice", request: {id: run}},
					{name: "withdraw", call: "record-choice", request: {
						id: run, reopen: true, basis: {"$": ["reread", "run", "choice", "basis"]}
					}},
					{name: "reopened", call: "show-item", request: {id: selected}, assert: [{path: ["item", "status"], value: "open"}]},
				]])
			}
		}
	}
}
if !profile.choices {
	cases: "choice-unsupported": {
		events: list.Concat([#Boot, [
			{name: "pour", call: "pour-steps", request: #ChoicePour, status: #Refused, reasons: ["choice-unsupported"]},
			{name: "still-empty", call: "list-items", request: {scope: "all"}, assert: [{path: ["items"], value: []}]},
			{name: "submit", call: "record-choice", request: {id: "missing", outcome: "send", basis: "missing"}
				status: #Refused, reasons: ["unsupported"]},
			{name: "public", call: "record-the-choice", request: {id: "missing"}, status: #Refused},
		]])
	}
}

if profile.picks {
	cases: {
		for outcome in ["pass", "filter-out", "undetermined"] {
			let gate = {"$": ["poured", "stepIds", 0]}
			let ship = {"$": ["poured", "stepIds", 1]}
			let run = {"$": ["poured", "rootId"]}
			"pick-\(outcome)": {
				events: list.Concat([#Boot, [
					{name: "poured", call: "pour-steps", request: #PickPour},
					{name: "view", call: "record-the-pick", request: {id: gate}, assert: [
						{path: ["pick", "eligible"], value: true},
					]},
					{name: "close-before", call: "close-item", request: {id: gate}, status: #Refused},
					{name: "held", call: "ready-items", assert: [{path: ["items"], each: ["id"], test: "nonmember", from: ship}]},
					{name: "report", call: "record-pick", request: {
						id: gate, result: outcome, basis: {"$": ["view", "pick", "basis"]}
					}
						// A terminal report with unverified native history is a safe refusal.
						if outcome != "undetermined" {status: ["completed", "failed", "blocked"]}
					},
					{name: "current", call: "record-the-pick", request: {id: gate}},
					{name: "ship-saved", call: "show-item", request: {id: ship}, assert: [
						{path: ["item", "status"], value: "open"},
					]},
					{name: "gate-saved", call: "show-item", request: {id: gate}},
					{name: "run-saved", call: "show-item", request: {id: run}},
					{name: "after-report", call: "ready-items"},
				]])
				facts: {result: outcome, family: "pick-report"}
			}
		}
	}
}
if !profile.picks {
	cases: "pick-unsupported": {
		events: list.Concat([#Boot, [
			{name: "pour", call: "pour-steps", request: #PickPour, status: #Refused, reasons: ["pick-unsupported"]},
			{name: "still-empty", call: "list-items", request: {scope: "all"}, assert: [{path: ["items"], value: []}]},
			{name: "submit", call: "record-pick", request: {id: "missing", result: "pass", basis: "missing"}
				status: #Refused, reasons: ["unsupported"]},
			{name: "public", call: "record-the-pick", request: {id: "missing"}, status: #Refused},
		]])
	}
}

// Reads after the adapter replies, including cases where it conservatively
// refuses to publish against native history it cannot certify.
#ObservedPick: {
	result:  "pass" | "filter-out" | "undetermined"
	replies: _
	let submittedReply = replies.report
	let savedGate = replies["gate-saved"].item
	let savedRoot = replies["run-saved"].item
	let ship = replies["ship-saved"].item
	let ready = [for row in replies["after-report"].items {row.id}]
	if submittedReply.status != "completed" {
		reason:  submittedReply.reason & "pick-waiting"
		pending: true & submittedReply.item.evidencePending
	}
	let verified = submittedReply.status == "completed"
	if verified {
		savedOutcome: result & replies.current.pick.report.result
	}
	let mode = {
		if verified {certainty: "current"}
		if !verified {certainty: "unverified"}
	}
	let submitted = result
	let policy = #PickAdmission & {evidence: mode.certainty, report: submitted}
	if policy.permitsWork {
		gate:     "closed" & savedGate.status
		delivery: true & list.Contains(ready, ship.id)
	}
	if policy.settlesExcluded {
		root:        "closed" & savedRoot.status
		disposition: "not-applicable" & replies.current.run.disposition
	}
	if !policy.permitsWork && !policy.settlesExcluded {
		gate: "open" & savedGate.status
		root: "open" & savedRoot.status
	}
	if !policy.permitsWork {delivery: true & !list.Contains(ready, ship.id)}
}
