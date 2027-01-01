// A policy for Cedar, to start from. Rehearse asks it about each part of a change:
//
//   {"policy": {"cedar": "policy/rehearse.cedar", "most": "50/day"}}         in rules.json or .github/rehearse.json
//
// forbid: nobody can approve it. permit: it may happen without a person, as often as `most` says. Anything else waits for a person, as ever.
// Try it on your earlier changes before it counts: set "enforce": false, and run `rehearse rules --replay`.

@id("Pay is for HR only")
forbid (principal, action, resource)
when { resource in [Table::"salaries", Table::"hr.salaries"] };

@id("Customers' data stays with us")
forbid (principal, action, resource)
when { context.carries.contains("sql:customers") && (resource is Website || resource is Address) }
unless { context has host && context.host like "*.acme.com" || context has domains && ["acme.com"].containsAll(context.domains) };

@id("Small refunds")
permit (principal, action == Action::"web:POST", resource == Website::"api.stripe.com")
when {
    context.path == "/v1/refunds" && context.args has amount && context.args.amount > 0 && context.args.amount <= 5000
};
