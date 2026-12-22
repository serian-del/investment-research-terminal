"""macOS desktop pieces: the menu bar ticker, the floating ticker strip and the app window.

`feed` and `install` are plain Python and run anywhere (they are what the tests cover);
`ticker` and `app` need macOS with the `mac` extra installed (`pip install -e ".[mac]"`).
"""

APP_NAME = "Investment Terminal"
TICKER_LABEL = "com.invterm.ticker"
BUNDLE_ID = "com.invterm.terminal"
