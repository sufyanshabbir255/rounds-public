# Design assets

`../DESIGN.md` is the brief — a self-contained description of Rounds, its two
audiences, every design token, the chart system, and the list of things that
most need design work. It is written to be pasted or uploaded on its own.

`screenshots/` holds current-state captures to pair with it. Design feedback
without visuals is guesswork; these show what the brief describes.

To refresh them, run the app and capture each page in your browser at 1400px
wide, in both themes:

    rounds/start.sh

    /admin                              batches-home
    /admin/batch/batch-1-spring-2026    batch-dashboard   <- the main screen
    /dashboard          (as a trainee)  trainee-dashboard
    /challenge/<slug>   (as a trainee)  challenge-editor
    /submission/<id>    (as a trainee)  submission-result
    /login                              login

Sign in with any password — dev mode accepts anything for a listed account.
