package tracker

import "list"

// The finite abstraction of the old assertions about admission. Under the
// subset order over possible decisions, the new policy must refine every
// applicable assertion and still admit the allowed case.
#LegacyAdmission: {
	needsClear:   bool
	membersClear: bool
	gatesClear:   bool
	legal:        #Permission
	if !needsClear {legal: "refuse"}
	if !membersClear {legal: "refuse"}
	if !gatesClear {legal: "refuse"}
	if needsClear && membersClear && gatesClear {legal: "admit"}
}

#AdmissionRefinement: {
	cases: [
		for needs in [false, true]
		for members in [false, true]
		for gates in [false, true] {
			let facts = {needsClear: needs, membersClear: members, gatesClear: gates}
			legacy:  #LegacyAdmission & facts
			current: #WorkPolicy & facts
			// Complete both sides so an empty or unresolved policy cannot
			// pass the implication vacuously.
			legacyAccepts: [legacy.legal]
			refinedAccepts: [current.decision]
			sound:    true & list.Contains(legacyAccepts, current.decision)
			complete: true & list.Contains(refinedAccepts, legacy.legal)
		},
	]
}

// Two edits model insertion/removal and replacement/restoration with all
// combinations of relevant, unrelated and unchanged relationships.
#BasisRefinement: {
	let edits = [
		{changed: [], relevant: false},
		{changed: ["unrelated"], relevant: false},
		{changed: ["approval"], relevant: true},
		{changed: ["inspection"], relevant: true},
		{changed: ["approval", "unrelated"], relevant: true},
		{changed: ["approval", "inspection"], relevant: true},
	]
	cases: [
		for first in edits for second in edits {
			let intermediate = {
				if first.relevant {token: "intermediate"}
				if !first.relevant {token: "old"}
			}
			let restored = {
				if second.relevant {token: "new", intermediateSubmission: "failed"}
				if !second.relevant {token: intermediate.token, intermediateSubmission: "completed"}
				if first.relevant || second.relevant {originalSubmission: "failed"}
				if !first.relevant && !second.relevant {originalSubmission: "completed"}
			}
			#BasisHistory & {
				support: ["approval", "inspection"]
				events: [
					{kind: "read", name: "issued", basis: "old"},
					{kind: "edit", changed: first.changed},
					{kind: "read", name: "intermediate", basis: intermediate.token},
					{kind: "edit", changed: second.changed},
					{kind: "read", name: "restored", basis: restored.token},
					{kind: "submit", using: "issued", returned: restored.originalSubmission},
					{kind: "submit", using: "intermediate", returned: restored.intermediateSubmission},
					{kind: "submit", using: "restored", returned: "completed"},
				]
			}
		},
	]
}
