/* LocalDive UI <-> service bridge.
 * Service -> UI : Python calls LD.apply(message); the page registers LD.handler.
 * UI -> service : LD.send(message) goes through QWebChannel ("bridge" object) to Python.
 * Without Qt (tests, browser) sent messages are kept in LD.outbox. */
(function () {
  const LD = (window.LD = window.LD || {})
  LD.outbox = []
  LD.log = []
  LD.handler = null
  const pending = []
  let bridge = null

  LD.apply = function (m) {
    if (typeof m === 'string') m = JSON.parse(m)
    LD.log.push(m)
    if (LD.log.length > 500) LD.log.shift()
    if (LD.handler) LD.handler(m)
  }

  LD.send = function (m) {
    const s = JSON.stringify(m)
    if (bridge) bridge.send(s)
    else if (window.__ldChannelExpected) pending.push(s)
    else {
      LD.outbox.push(m)
      if (LD.outbox.length > 500) LD.outbox.shift()
    }
  }

  if (window.qt && window.qt.webChannelTransport && window.QWebChannel) {
    window.__ldChannelExpected = true
    new QWebChannel(window.qt.webChannelTransport, ch => {
      bridge = ch.objects.bridge
      pending.splice(0).forEach(s => bridge.send(s))
      LD.ready = true
    })
  }
})()
