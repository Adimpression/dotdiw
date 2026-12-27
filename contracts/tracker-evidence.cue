package tracker

// The facts are (item, role) pairs. Explicit prerequisites require work
// whether the consumer was reached as work or as context. Containment sends
// context toward enclosing owners, and work toward required members.
#EvidenceRole: "work" | "context"

#EvidenceRule: {
	from:      #EvidenceRole
	to:        #EvidenceRole
	direction: "forward" | "reverse"
}

#EvidenceSeed: {
	role:               #EvidenceRole
	excludeWorkOnOwner: bool
}

evidenceOrder: {
	rules: [string]: [...#EvidenceRule]
	seeds: [string]: #EvidenceSeed

	rules: {
		dependency: [
			for role in ["context", "work"] {
				from: role, to: "work", direction: "forward"
			},
		]
		containment: [
			for role in ["context", "work"] {
				from: role, to: "context", direction: "reverse"
			},
			{from: "work", to: "work", direction: "forward"},
		]
	}
	seeds: {
		required: {role: "work", excludeWorkOnOwner: false}
		choice: {role: "context", excludeWorkOnOwner: true}
	}
}

// A verified alternative excludes an implicit attachment. An explicit
// prerequisite has to remain binding even when both links exist.
#BranchEvidence: {
	explicit:        bool
	attached:        bool
	owner:           string
	selected:        *"" | string
	requiredOutcome: string
	verified:        bool
	let verdict = outcome
	outcome: string
	if verified {outcome: selected}
	if !verified {outcome: ""}
	reached:  explicit || attached
	required: explicit || (attached && (outcome == "" || outcome == requiredOutcome))
	let binding = required
	let held = binding && verdict != requiredOutcome
	observed: {
		waiting:  held
		required: binding
		authorizers: [...string]
	}
	let names = observed.authorizers
	authorizers: #IDs & {
		expected: [if reached {owner}]
		observed: names
	}
}
