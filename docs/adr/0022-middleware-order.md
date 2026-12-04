# 0022: The order of the HTTP middleware

## Context

Starlette runs the middleware added last first. Several layers in
`app/main.py` depend on each other: one needs the signed-in user, one reads the
request body, one renders errors people see.

## Decision

From outermost to innermost:

1. Security headers wrap every response, including 403, 429, 503 and login
   redirects produced by the layers inside.
2. The rate limit and auth both run before CSRF, so a refused request never has
   its body read: CSRF is the only layer that reads a request body.
3. The language is resolved between auth, since it needs the user's setting,
   and CSRF, since CSRF errors are shown to people in their language.

## Consequences

- A new middleware is added at the place this order names, and
  `app.add_middleware` calls stay in reverse of it.
