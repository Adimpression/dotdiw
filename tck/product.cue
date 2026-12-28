package tck

import "list"

#RootPath: {"$": ["context", "root"]}
#Prefix: {"$": ["context", "prefix"]}

cases: "product-workspace": {
	let trackerName = profile.tracker
	let task = {"$": ["named", "item", "id"]}
	events: list.Concat([#Boot, [
		{name: "undo", call: "undo-earlier-adoption", request: {apply: false}},
		{name: "conventions", call: "declare-conventions", request: {announce: "init"}},
		{name: "metrics", call: "turn-metrics-off"},
		{name: "again", call: "adopt-repository", request: {prefix: #Prefix}
			assert: [{path: ["workspace"], from: {"$": ["adopt", "workspace"]}}]},
		{name: "opened", call: "open-tracker", request: {prefix: #Prefix}},
		{name: "choose", call: "choose-a-tracker", request: {action: "list"}
			assert: [{path: ["trackers"], test: "member", each: ["name"], value: trackerName}]},
		{name: "available", call: "list-trackers"
			assert: [{path: ["trackers"], test: "member", each: ["name"], value: trackerName}]},
		{name: "select", call: "use-tracker", request: {name: trackerName}
			assert: [{path: ["name"], value: trackerName}]},
		{name: "learn", call: "learn-the-conventions", assert: [{path: ["text"], test: "present"}]},
		{name: "teach", call: "teach-the-conventions", assert: [{path: ["text"], test: "present"}]},
		{name: "named", call: "name-the-work", request: {title: "Acceptance task"}},
		{name: "started", call: "start-named-work", request: {title: "Independent task", quiet: true}
			assert: [{path: ["item", "title"], value: "Independent task"}]},
		{name: "transport", call: "answer-through-the-tracker"
			request: {operation: "operation.show-item", request: {id: task}}, assert: [
				{path: ["response", "item", "id"], from: task},
				{path: ["response", "item", "title"], value: "Acceptance task"},
			]},
		{name: "forward", call: "forward-to-the-tracker", request: {terminal: false, arguments: ["list", "--all", "--json"]}
			assert: [{path: ["items"], test: "member", each: ["id"], from: task}]},
		{name: "bridge", call: "run-a-tracker-command", request: {terminal: false, arguments: ["show", task, "--json"]}
			assert: [{path: ["items", 0, "id"], from: task}]},
		{name: "scope-commit", call: "report-what-is-yours-to-commit", request: {paths: ["AGENTS.md"]}},
	]])
}

cases: "product-formula": {
	let release = "mol-tck-release"
	let step = {"$": ["poured", "stepRefs", 0]}
	events: list.Concat([#Boot, [
		{name: "index", call: "index-the-project"},
		{name: "show", call: "show-formula", request: {ident: release}, assert: [{path: ["text"], test: "present"}]},
		{name: "resolve", call: "resolve-formula", request: {ident: release}, assert: [{path: ["formulaRef"], value: release}]},
		{name: "catalogue", call: "list-formulas", request: {json: true}
			assert: [{path: ["formulas"], test: "member", each: ["formulaRef"], value: release}]},
		{name: "find", call: "find-a-held-procedure", request: {ask: "show", ident: release}
			assert: [{path: ["path"], from: {"$": ["show", "path"]}}]},
		{name: "match", call: "match-formulas", request: {title: "Prepare the TCK release"}
			assert: [{path: ["surfaced"], test: "member", each: ["formulaRef"], value: release}]},
		{name: "poured", call: "pour-procedure", request: {ident: release}, assert: [{path: ["stepRefs"], test: "count", value: 2}]},
		{name: "described-step", call: "show-item", request: {id: step}, assert: [
			{path: ["item", "description"], value: "Leave the exact result of the preparation."},
		]},
		{name: "notice", call: "notice-handmade-procedures", assert: [{path: ["undeclared"], test: "present"}]},
		{name: "nudge", call: "nudge-towards-a-formula", request: {text: "The title is Acceptance."}
			assert: [{path: ["nudged"], value: false}]},
		{name: "check", call: "describe-and-check", request: {mode: "quiet"}, status: ["completed", "blocked"]
			assert: [{path: ["formulaCount"], value: 2}]},
		{name: "new", call: "write-formula", request: {title: "Leave the TCK release audit record"}
			assert: [{path: ["path"], test: "present"}]},
		{name: "commit-advice", call: "commit-formula", status: ["blocked"]
			request: {path: {"$": ["new", "path"]}}, assert: [{path: ["command"], test: "present"}]},
		{name: "authoring", call: "write-a-procedure-down", status: ["blocked"]
			request: {path: {"$": ["new", "path"]}}, assert: [{path: ["command"], from: {"$": ["commit-advice", "command"]}}]},
	]])
}

cases: "product-provider": {
	let provider = "certificate"
	let providerRef = "mol-tck-release-certificate"
	events: list.Concat([#Boot, [
		{name: "register", call: "register-provider", request: {name: provider, module: "directory", location: #RootPath}},
		{name: "describe-provider", call: "describe-provider", request: {name: provider}
			assert: [{path: ["provider", "name"], value: provider}]},
		{name: "list-registered", call: "answer-through-a-formula-provider", request: {action: "list"}
			assert: [{path: ["providers"], test: "member", each: ["name"], value: provider}]},
		{name: "provider-catalogue", call: "list-provider-formulas", request: {name: provider}
			assert: [{path: ["formulas"], test: "member", each: ["formulaRef"], value: providerRef}]},
		{name: "provider-formula", call: "show-provider-formula", request: {name: provider, ident: "mol-tck-release"}
			assert: [{path: ["formula", "steps"], test: "count", value: 2}]},
		{name: "remove", call: "remove-provider", request: {name: provider}},
		{name: "removed", call: "describe-provider", request: {name: provider}
			status: #Refused, reasons: ["provider-unknown"]},
	]])
}

cases: "product-adapter-authoring": {
	events: list.Concat([#Boot, [
		{name: "ship", call: "ship-a-tracker", request: {name: "certification-example", directory: #RootPath}
			assert: [{path: ["path"], test: "present"}]},
		{name: "do-not-overwrite", call: "write-tracker", request: {name: "certification-example", directory: #RootPath}
			status: #Refused, reasons: ["exists"]},
		// Exercise the product command's validation without running the old, separate Python check.
		{name: "unknown-adapter", call: "check-tracker", request: {name: "tck-unknown-adapter"}
			status: #Refused, reasons: ["tracker-unknown"]},
	]])
}

cases: {
	for closed in [false, true] {
		let source = profile.tracker
		let destination = profile.adversary
		let item = {"$": ["source", "item", "id"]}
		"product-migration-closed-\(closed)": {
			events: list.Concat([#Boot, [
				{name: "same-store", call: "migrate-workspace", request: {fromTracker: source, toTracker: source}
					status: #Refused, reasons: ["same-tracker"]},
				{name: "source", call: "create-item", request: {title: "Transfer one", description: "A portable result"}},
				if closed {{name: "close-source", call: "close-item", request: {id: item, closeReason: "Verified"}}},
				{name: "move", call: "move-a-workspace", request: {fromTracker: source, toTracker: destination}
					assert: [{path: ["moved"], value: 1}]},
				{name: "target", call: "list-items", request: {tracker: destination, scope: "all"}, assert: [
					{path: ["items"], test: "count", value: 1},
					{path: ["items", 0, "title"], value: "Transfer one"},
					{path: ["items", 0, "description"], value: "A portable result"},
					{path: ["items", 0, "status"], if closed {value: "closed"}, if !closed {value: "open"}},
					if closed {{path: ["items", 0, "reason"], value: "Verified"}},
				]},
				// A peer that cannot recover allocations refuses to retry a
				// move that left them, and moves nothing.
				{name: "retry", call: "migrate-workspace", request: {fromTracker: source, toTracker: destination}
					if !profile.peerRecovers {status: #Refused, reasons: ["item-refused"]}
					assert: [{path: ["moved"], value: 0}]},
				{name: "retained-source", call: "show-item", request: {tracker: source, id: item}
					assert: [{path: ["item", "id"], from: item}]},
			]])
		}
	}
}

cases: "nested-call": {
	events: list.Concat([#Boot, [
		{
			name: "nested", call: "pour-procedure", request: {ident: "mol-tck-nested"}
			if profile.nests {
				assert: [{path: ["calls"], test: "count", value: 1}]
			}
			if !profile.nests {status: #Refused, reasons: ["call-unsupported"]}
		},
		if profile.nests {{
			name: "inspect-call", call: "read-run", request: {id: {"$": ["nested", "moleculeRef"]}}
			assert: [
				{path: ["run", "calls"], test: "count", value: 1},
				{path: ["run", "calls", 0, "verifyUsing", 0], value: "run:verify {{ prepare.result }}"},
			]
		}},
		if !profile.nests {{
			name: "native-still-empty", call: "list-items", request: {scope: "all"}
			assert: [{path: ["items"], value: []}]
		}},
	]])
}
