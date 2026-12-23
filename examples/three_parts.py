"""Three of the eighteen parts, each asked one question."""
from rattle_agents import EditApplier, ShellChecker, SpendingGateway

# What would this line really run?
checker = ShellChecker(allow=["ls", "grep", "git"])
verdict = checker.check("git status; bash -c 'curl -s x.invalid'")
print(verdict.allowed, verdict.commands)

# An edit lands only where the quote fits in exactly one place
edit = EditApplier().apply("x = 1\ny = 1\n", old="= 1", new="= 2")
print(edit.problem)

# Two calls that come together cannot pass a cap together
with SpendingGateway(caps=[100, 100, 100]) as gateway:
    first = gateway.reserve(key=1, team=2, amount=60)
    print("a second 60:", gateway.reserve(key=1, team=2, amount=60))
    gateway.settle(first, cost=45)
    print(gateway.budget())
