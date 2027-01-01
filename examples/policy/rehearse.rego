# A policy for OPA (Open Policy Agent), to start from. Rehearse asks it about each part of a change:
#
#   {"policy": {"opa": "policy/", "query": "data.rehearse.decision", "most": "50/day"}}         in rules.json or .github/rehearse.json
#
# deny: nobody can approve it. allow: it may happen without a person, as often as `most` says. Anything else waits for a person, as ever.
# Try it on your earlier changes before it counts: set "enforce": false, and run `rehearse rules --replay`.
package rehearse

default decision := {"decision": "ask"}

decision := {"decision": "deny", "reason": "Pay is for HR only"} if {
	input.resource.type == "Table"
	input.resource.id in {"salaries", "hr.salaries"}
} else := {"decision": "deny", "reason": "Customers' data stays with us"} if {
	"sql:customers" in input.context.carries
	outward
} else := {"decision": "escalate", "reason": "More than $500", "approvers": ["finance@acme.com"]} if {
	refund
	input.context.args.amount > 50000
} else := {"decision": "allow"} if {
	refund
	input.context.args.amount > 0
	input.context.args.amount <= 5000
}

refund if {
	input.action == "web:POST"
	input.resource.id == "api.stripe.com"
	input.context.path == "/v1/refunds"
}

outward if {
	startswith(input.action, "web:")
	not endswith(input.resource.id, ".acme.com")
}

outward if {
	input.action == "email:send"
	not endswith(input.resource.id, "@acme.com")
}
