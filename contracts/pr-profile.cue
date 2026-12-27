package release

import (
	"strconv"
	"strings"
)

// A target is either a version tag with one major or an explicitly unversioned PR.
#Target: "unversioned" | =~"^v?(0|[1-9][0-9]*)\\.[0-9]+\\.[0-9]+(-[0-9A-Za-z.-]+)?(\\+[0-9A-Za-z.-]+)?$"

// The two profiles are disjoint. The declared tag determines the checks.
#ReleaseProfile: {
	tag:     #Target
	profile: "essential" | "full"
	if tag == "unversioned" {
		profile: "full"
	}
	if tag != "unversioned" {
		let major = strconv.Atoi(strings.Split(strings.TrimPrefix(tag, "v"), ".")[0])
		if mod(major, 2) == 0 {profile: "essential"}
		if mod(major, 2) == 1 {profile: "full"}
	}
}

release: #ReleaseProfile & {
	tag: string @tag(tag)
}
