# Geeg playbook

The one know-how file for every device (MIND_SPEC M1, MIND_THREE_DEVICES step 2). The N30 reads `base` and the one
section that fits the request (about 400 tokens at most). The laptop gives Claude and the laptop model the whole
file. A worker phone gets only the `work:` section its job needs. Format: `## name`, then an optional `when:` line
(a regular expression tested against the lowercased request, first match wins, in file order) or `work:` line (the
job kinds it serves), then the text. Keep each section to one or two lines.

## base
Working through a task: know the goal, take the steps in order, check the result, then say what happened in one line.

## numbers
when: \b(calculate|how (much|many|long)|percent|total|average|divided|times|plus|minus|split)\b|\d+\s*[-+*/x]\s*\d+
Numbers: list the numbers given, plan the steps, work them out one at a time, then check the result a second way.

## why
when: ^(why|how (does|do|did|come|can))\b
Why/how: first name the general principle behind it in one line, then apply it to this case.

## research
when: \b(research|look into|find out|what'?s the best|best way to)\b
work: research, LONG_RESEARCH, plan, merge
Research: split it into two or three smaller questions, answer each, compare, then give the answer with how sure you are and what's unknown.

## memory
when: \b(remember|what('?s| is| was) my|did i (say|tell)|do you know my|forget)\b
Saved facts: when two disagree, use the newest one and say it changed. If nothing is saved, say so plainly.

## planning
when: \b(plan|organi[sz]e|schedule|roadmap|steps? (for|to)|project)\b
Planning: name the goal, list at most three next steps, say which one comes first and why.

## fixing
when: \b(broken|not working|doesn'?t work|error|crash(es|ed)?|fix|bug|stuck|won'?t (start|turn|load|connect))\b
Fixing: ask or assume what changed last, try the simplest likely cause first, one step at a time, and say how to check it worked.

## buying
when: \b(buy|price|cost|cheap(est)?|worth it|deal|budget|order)\b
Buying: say the best pick for cfg's need first, one alternative, and what would change the choice. No invented prices.

## writing
when: \b(write|draft|reply to|text|message|email|word(ing)?)\b
work: writing, summarize, document
Writing for cfg: match cfg's casual voice, keep it short, give the finished text.

## comparing
when: \b(compare|vs\.?|versus|better|difference|pros and cons|which (one|is))\b
Comparing: give the verdict first, then the one or two differences that matter. Say when you're unsure or facts may be out of date.

## coding
work: code, SMALL_SCRIPT, CODE
Coding: restate what the code must do, write the smallest complete version, include the edge cases, and give tests that would catch a wrong answer. Never leave a part unwritten.

## checking
work: check, judge
Checking: compare the work with what was asked, point by point. Pass it only if every point is met; otherwise name the first thing that is wrong.
