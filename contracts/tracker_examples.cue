package tracker

import "list"

// Standalone examples, including invalid observations, are ordinary data
// here. The runner checks each against the named contract.
#Example: {
	schema:     string
	input:      _
	reject:     *false | bool
	diagnostic: *"" | string
}

examples: {
	[name=string]: #Example
	admission: {schema: "#AdmissionRefinement", input: {}}
	basis: {schema: "#BasisRefinement", input: {}}

	let slot = "{{scan.ref}}"
	let regionToken = "{{scan.region}}"
	let west = "west"
	let claimCases = [
		{a: {}, b: {}, open: [slot, regionToken], text: "audit \(slot) \(regionToken)"},
		{a: {ref: "A", region: west}, b: {ref: "A"}, open: [], text: "audit A west"},
		{a: {ref: "A"}, b: {region: west}, open: [slot, regionToken], text: "audit \(slot) \(regionToken)"},
		{a: {ref: "A", region: west}, b: {ref: "B", region: west}, open: [slot], text: "audit \(slot) west"},
		{a: {ref: "two words", region: west}, b: {}, open: [slot], text: "audit \(slot) west"},
	]
	for i, c in claimCases for wrong in [false, true] if !wrong || len(c.open) > 0 {
		"claim-\(i)-\(wrong)": {
			schema: "#ClaimProjection"
			reject: wrong
			input: {
				published: ["A", "B"]
				sources: {
					A: {step: "scan", values: c.a}
					B: {step: "scan", values: c.b}
				}
				instructions: "": ["audit \(slot) \(regionToken)"]
				if wrong {run: {verifyUsing: ["audit A west"], open: []}}
				if !wrong {run: {verifyUsing: [c.text], open: c.open}}
			}
		}
	}
	projection: {
		schema:     "#ProjectionFrame"
		reject:     true
		diagnostic: "token"
		input: {
			items: A: {
				id: "A"
				views: {
					show: {id: "A", etag: "current"}
					ready: {id: "A", etag: "old"}
				}
			}
		}
	}
	settlement: {
		schema:     "#SettlementAccess"
		reject:     true
		diagnostic: "admission"
		input: {
			phase: A: "pending"
			actions: [{operation: "close", requires: ["A"], reply: {status: "completed", closedIds: ["A"]}}]
		}
	}
	for during in [
		{token: "old", status: "failed", error: "distinctBases"},
		{token: "current", status: "completed", error: "submissions"},
		{token: "current", status: "failed", error: ""},
	] {
		"basis-\(during.token)-\(during.status)": {
			schema:     "#BasisHistory"
			reject:     during.error != ""
			diagnostic: during.error
			input: {
				support: ["sign-off"]
				events: [
					{kind: "read", name: "issued", basis: "old"},
					{kind: "edit", changed: ["sign-off"]},
					{kind: "edit", changed: ["sign-off"]},
					{kind: "read", name: "restored", basis: during.token},
					{kind: "submit", using: "issued", returned: during.status},
				]
			}
		}
	}
	for owner in ["B", "Missing"] {
		"scope-\(owner)": {
			schema: "#Readiness"
			reject: true
			input: {
				graph: tasks: {
					A: {rank: 0, needs: [], scope: parent: owner}
					B: {rank: 1, needs: [], scopeRank: 1, scope: caller: "A"}
				}
				state: {A: "open", B: "open"}
				observed: ["B"]
				watch: ["B"]
			}
		}
		"dependency-\(owner)": {
			schema: "#DependencyOrder"
			reject: true
			input: tasks: {
				A: {rank: 0, needs: [owner]}
				B: {rank: 1, needs: ["A"]}
			}
		}
	}
	let opened = {A: "open", B: "open"}
	let transitions = [
		{target: "A", operation: "close", state: "closed", returned: {status: "completed", closedIds: ["A"]}},
		{target: "B", operation: "start", state: "in_progress", returned: {status: "completed", item: id: "B"}},
		{target: "B", operation: "close", state: "closed", returned: {status: "completed", closedIds: ["B"]}},
		{target: "A", operation: "reopen", state: "open", returned: {status: "completed", item: id: "A"}},
	]

	// The six linear extensions of 0 < 3 and 1 < 2.
	for i, schedule in [[0, 1, 2, 3], [0, 1, 3, 2], [0, 3, 1, 2], [1, 0, 2, 3], [1, 0, 3, 2], [1, 2, 0, 3]] {
		"handoff-\(i)": {
			schema: "#Trace"
			reject: i != 0
			input: {
				graph: tasks: {A: {rank: 0, needs: []}, B: {rank: 1, needs: ["A"]}}
				initial: opened
				events: [for j, index in schedule {
					let action = transitions[index]
					target:    action.target
					operation: action.operation
					returned:  action.returned
					let prefix = schedule[:j+1]
					saved: {
						if list.Contains(prefix, 0) && !list.Contains(prefix, 3) {A: "closed"}
						if !list.Contains(prefix, 0) || list.Contains(prefix, 3) {A: "open"}
						if list.Contains(prefix, 2) {B: "closed"}
						if list.Contains(prefix, 1) && !list.Contains(prefix, 2) {B: "in_progress"}
						if !list.Contains(prefix, 1) {B: "open"}
					}
				}]
			}
		}
	}
	for i, example in [
		{ids: ["A"], saved: {A: "closed", B: "open"}, failure: ""},
		{ids: ["B"], saved: {A: "closed", B: "open"}, failure: "receiptCheck"},
		{ids: ["A"], saved: {B: "open"}, failure: "savedStateCheck"},
		{ids: ["A"], saved: {A: "open", B: "closed"}, failure: "savedStateCheck"},
	] {
		"close-\(i)": {
			schema:     "#Trace"
			reject:     example.failure != ""
			diagnostic: example.failure
			input: {
				graph: tasks: {A: {rank: 0, needs: []}, B: {rank: 0, needs: []}}
				initial: opened
				events: [{
					operation: "close", target: "A", saved: example.saved
					returned: {status: "completed", closedIds: example.ids}
				}]
			}
		}
	}
}
