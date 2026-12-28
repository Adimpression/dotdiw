package tck

import (
	"list"
	"strings"
)

// Precedence is an order on occurrences, not on operation names. A refused
// operation is still an occurrence and may precede the event that enables it.
#Order: {
	names: list.MinItems(1) & list.UniqueItems & [...string]
	after: [string]: list.UniqueItems & [...string]
	let edges = after
	validEdges: [for name, predecessors in edges for predecessor in predecessors {
		true & (list.Contains(names, name) && list.Contains(names, predecessor) && name != predecessor)
	}]
	let generated = (#LinearExtensions & {remaining: names, precedence: edges}).orders
	let unconstrained = {for event in names {"\(event)": []}}
	let permutations = (#LinearExtensions & {remaining: names, precedence: unconstrained}).orders
	let unrestricted = list.UniqueItems & permutations
	let factorial = list.Product([for i, _ in names {i + 1}])
	permutationCount: true & (len(unrestricted) == factorial)
	let selected = [
		for sequence in unrestricted {
			let rank = (#Rank & {order: sequence}).index
			if len([for item, predecessors in edges for need in predecessors if rank[need] > rank[item] {need}]) == 0 {sequence}
		},
	]
	let missed = [for sequence in selected if !list.Contains(generated, sequence) {sequence}]
	complete: true & (len(generated) == len(selected) && len(missed) == 0)
	if complete && permutationCount {schedules: list.MinItems(1) & generated}
}

// Every enabled first event is taken once. Each branch removes only that event.
// A cyclic relation has no extension and cannot satisfy #Order.
#LinearExtensions: {
	remaining: [...string]
	precedence: [string]: [...string]
	orders: [...[...string]]
	if len(remaining) == 0 {orders: [[]]}
	if len(remaining) > 0 {
		let all = remaining
		let edges = precedence
		orders: list.Concat([
			for next in all
			if len([for required in edges[next] if list.Contains(all, required) {required}]) == 0 {
				let suffixes = (#LinearExtensions & {
					remaining: [for name in all if name != next {name}]
					precedence: edges
				}).orders
				[for suffix in suffixes {list.Concat([[next], suffix])}]
			},
		])
	}
}

#Rank: {
	order: [...string]
	index: {for position, name in order {"\(name)": position}}
}

// A weak order ranks its elements; elements of one rank are incomparable.
// Its linear extensions are the rank groups in rank order, each group
// permuted, so there are exactly the product of the groups' factorials. Each
// extension is read off a mixed-radix index, one digit per group, so nothing
// recurses over the groups. Count, distinctness and monotone ranks are checked,
// which makes the enumeration complete without trying every permutation.
#WeakOrderPaths: {
	groups: [...list.MinItems(1) & [...string]]
	// A trace may take one step more than once, in different groups; then
	// only the count and distinctness of its extensions are checked.
	repeats: *false | bool
	let ranked = groups
	let orders = [for group in ranked {
		(#LinearExtensions & {remaining: group, precedence: {for name in group {"\(name)": []}}}).orders
	}]
	let sizes = [for choices in orders {len(choices)}]
	let below = [for i, _ in sizes {list.Product([for j, size in sizes if j > i {size}])}]
	let total = list.Product(sizes)
	paths: [for index in list.Range(0, total, 1) {
		list.Concat([for i, choices in orders {choices[mod(div(index, below[i]), sizes[i])]}])
	}]
	let extensions = paths
	distinct: list.UniqueItems & extensions
	count: true & (len(extensions) == list.Product([for group in ranked {list.Product([for i, _ in group {i + 1}])}]))
	if !repeats {
		let rank = {for index, group in ranked for name in group {"\(name)": index}}
		whole: [for p in extensions {true & (len(p) == len(rank))}]
		permutations: [for p in extensions {list.UniqueItems & p}]
		monotone: [for p in extensions for i, name in p if i > 0 {true & (rank[p[i-1]] <= rank[name])}]
	}
}

// Every maximal walk from one state that takes no transition twice. On an
// acyclic graph these are its maximal chains; a cycle is walked once round.
#Walk: {
	edges: [...{id: string, from: string, to: string}]
	at: string
	used: [...string]
	paths: [...[...string]]
	let all = edges
	let here = at
	let taken = used
	let next = [for e in all if e.from == here && !list.Contains(taken, e.id) {e}]
	if len(next) == 0 {paths: [[]]}
	if len(next) > 0 {
		paths: list.Concat([
			for e in next {
				let suffixes = (#Walk & {edges: all, at: e.to, used: list.Concat([taken, [e.id]])}).paths
				[for suffix in suffixes {list.Concat([[e.id], suffix])}]
			},
		])
	}
}

#Distinct: {
	items: [...]
	let all = items
	out: [for i, x in all if !list.Contains(list.Take(all, i), x) {x}]
}

// The projection of a run onto an alphabet: its letters that are in it, in
// order. A run realizes a path exactly when its projection onto the path's
// letters is the path.
#Projection: {
	run: [...string]
	alphabet: [...string]
	let letters = alphabet
	out: [for x in run if list.Contains(letters, x) {x}]
	text: strings.Join(out, "\n")
}
