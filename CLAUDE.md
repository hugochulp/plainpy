# Developing plainpy

## Line budgets

A budget for a change counts statements, not physical lines: `python3 dev/budget.py [base]` (default `HEAD`)
compares each changed Python file with the working tree. Layout costs nothing: blank lines, comments, line breaks,
parentheses that change no meaning, trailing commas and quote style. Report its numbers against the budget.

## Style

plainpy's own code should be as comfortable to read as the code it asks for.

- Separate the steps of a function with a blank line, as the standard library does.
- Use an `if` statement, not a conditional expression, when there is more than one condition; never nest them.
- Use `:=` only where it saves repeating a call or a lookup.
- A line that needs most of the 120 columns is usually doing several things: give the steps names.
- Simplifying removes code paths, structure, duplication and dead code. It never removes blank lines or line
  breaks, and never merges statements to save lines.

Brief every simplifying or reviewing agent with this section.
