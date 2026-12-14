function createSuspensionSocket(options = {}) {
    const PING_INTERVAL_MS = 100;
    const HEARTBEAT_TIMEOUT_MS = 2000;
    const RECONNECT_DELAY_MS = 1000;

    let ws = null;
    let clientId = null;
    let connected = false;
    let unloading = false;
    let lastMessageAt = 0;
    let pingTimer = null;
    let reconnectTimer = null;

    const WIFI_ICON_SVG = `
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M1.42 9a16 16 0 0 1 21.16 0"/>
            <path d="M5 12.55a11 11 0 0 1 14.08 0"/>
            <path d="M8.53 16.11a6 6 0 0 1 6.95 0"/>
            <circle cx="12" cy="19.5" r="1.2" fill="currentColor" stroke="none"/>
            <line class="conn-slash" x1="2" y1="2" x2="22" y2="22"/>
        </svg>
    `;

    function updateIndicator(isConnected, stateLabel) {
        const indicator = document.getElementById(options.indicatorId || 'conn-indicator');
        if (!indicator) return;
        if (!indicator.dataset.initialized) {
            indicator.innerHTML = WIFI_ICON_SVG;
            indicator.dataset.initialized = 'true';
        }
        indicator.classList.remove('connected', 'disconnected', 'connecting');
        if (isConnected) {
            indicator.classList.add('connected');
            indicator.title = 'WebSocket Connected';
            indicator.setAttribute('aria-label', 'WebSocket Connected');
        } else if (stateLabel === 'connecting') {
            indicator.classList.add('connecting');
            indicator.title = 'Connecting to WebSocket...';
            indicator.setAttribute('aria-label', 'Connecting to WebSocket');
        } else {
            indicator.classList.add('disconnected');
            indicator.title = 'WebSocket Disconnected';
            indicator.setAttribute('aria-label', 'WebSocket Disconnected');
        }
    }

    function notifyStatus(isConnected, stateLabel) {
        updateIndicator(isConnected, stateLabel);
        if (typeof options.onStatusChange === 'function') {
            options.onStatusChange(isConnected, stateLabel);
        }
    }

    function clearTimers() {
        if (pingTimer) {
            clearInterval(pingTimer);
            pingTimer = null;
        }
        if (reconnectTimer) {
            clearTimeout(reconnectTimer);
            reconnectTimer = null;
        }
    }

    function handleDisconnect(stateLabel = 'disconnected') {
        const wasConnected = connected;
        connected = false;
        clientId = null;
        clearTimers();
        if (wasConnected || stateLabel === 'disconnected') {
            notifyStatus(false, stateLabel);
        }
        if (!unloading && !reconnectTimer) {
            reconnectTimer = setTimeout(connect, RECONNECT_DELAY_MS);
        }
    }

    function connect() {
        if (unloading) return;
        if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
            return;
        }

        clearTimers();
        notifyStatus(false, 'connecting');

        const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const socket = new WebSocket(`${protocol}//${window.location.host}/ws`);
        ws = socket;

        socket.onopen = () => {
            if (ws !== socket) return;
            lastMessageAt = Date.now();
            pingTimer = setInterval(() => {
                if (ws !== socket || socket.readyState !== WebSocket.OPEN) return;
                if (Date.now() - lastMessageAt > HEARTBEAT_TIMEOUT_MS) {
                    console.warn(`[WS] ${new Date().toISOString()} Heartbeat timeout; closing socket`);
                    socket.close(4000, 'Heartbeat timeout');
                    return;
                }
                try {
                    socket.send(JSON.stringify({ type: 'ping' }));
                } catch (e) {
                    socket.close();
                }
            }, PING_INTERVAL_MS);
        };

        socket.onmessage = (event) => {
            if (ws !== socket) return;
            lastMessageAt = Date.now();
            let msg;
            try {
                msg = JSON.parse(event.data);
            } catch (e) {
                return;
            }

            if (msg.type === 'connected') {
                clientId = msg.client_id;
                connected = true;
                console.info(`[WS] ${new Date().toISOString()} Connected (client_id=${clientId.slice(0, 8)})`);
                notifyStatus(true, 'connected');
            } else if (msg.type === 'control_ack') {
                if (typeof options.onControlAck === 'function') {
                    options.onControlAck(msg);
                }
            } else if (msg.type === 'estop_ack') {
                if (typeof options.onEstopAck === 'function') {
                    options.onEstopAck(msg);
                }
            }
        };

        socket.onclose = (event) => {
            if (ws !== socket) return;
            console.warn(`[WS] ${new Date().toISOString()} Disconnected (code=${event.code}, reason=${event.reason || 'none'})`);
            ws = null;
            handleDisconnect('disconnected');
        };

        socket.onerror = () => {
            if (ws !== socket) return;
            if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING) {
                socket.close();
            }
        };
    }

    function sendJSON(payload) {
        if (!ws || ws.readyState !== WebSocket.OPEN || !connected) {
            return false;
        }
        try {
            ws.send(JSON.stringify(payload));
            return true;
        } catch (e) {
            return false;
        }
    }

    function closeCleanly() {
        unloading = true;
        clearTimers();
        if (ws && ws.readyState === WebSocket.OPEN) {
            try {
                ws.send(JSON.stringify({ type: 'disconnect' }));
                ws.close(1000, 'Page unloading');
            } catch (e) {
                // Ignore errors during page unload
            }
        }
        connected = false;
        clientId = null;
    }

    window.addEventListener('pagehide', closeCleanly);
    window.addEventListener('beforeunload', closeCleanly);
    window.addEventListener('pageshow', (event) => {
        if (event.persisted) {
            unloading = false;
            connect();
        }
    });

    connect();

    return {
        isConnected: () => connected,
        getClientId: () => clientId,
        sendControl: (action, bypassLimits = false) => sendJSON({
            type: 'control',
            action,
            bypass_limits: bypassLimits
        }),
        sendEstop: () => sendJSON({ type: 'estop' }),
        close: closeCleanly
    };
}

function createSuspensionController(options = {}) {
    const bypassLimits = Boolean(options.bypassLimits);
    const readyStatus = options.readyStatus || 'Status: Idle';
    const errorPrefix = options.errorPrefix || 'ERROR: ';
    const statusEl = document.getElementById(options.statusId || 'status');

    let activeAction = null;
    let isBusy = false;
    let wsConnected = false;

    document.querySelectorAll('button').forEach((btn) => {
        btn.addEventListener('contextmenu', (e) => e.preventDefault());
        btn.addEventListener('selectstart', (e) => e.preventDefault());
    });
    window.oncontextmenu = (e) => {
        e.preventDefault();
        e.stopPropagation();
        return false;
    };

    function clearActiveButtons() {
        document.querySelectorAll('button').forEach((btn) => btn.classList.remove('active'));
    }

    function setStatus(text) {
        if (statusEl) statusEl.innerText = text;
    }

    function syncControlsState() {
        const extraCheck = typeof options.shouldDisableButton === 'function'
            ? options.shouldDisableButton
            : () => false;
        const baseDisabled = isBusy || !wsConnected;
        document.querySelectorAll('.ctrl-btn').forEach((btn) => {
            btn.disabled = baseDisabled || Boolean(extraCheck(btn));
            if (btn.disabled) btn.classList.remove('active');
        });
    }

    const wsClient = createSuspensionSocket({
        indicatorId: options.indicatorId || 'conn-indicator',
        onStatusChange: (connected, stateLabel) => {
            wsConnected = connected;
            if (connected) {
                if (statusEl && statusEl.innerText.startsWith('Disconnected')) {
                    setStatus(readyStatus);
                }
            } else {
                activeAction = null;
                if (stateLabel !== 'connecting') {
                    setStatus('Disconnected — Suspension Stopped');
                }
            }
            syncControlsState();
        },
        onControlAck: (msg) => {
            if (!msg.ok) {
                activeAction = null;
                clearActiveButtons();
                setStatus(errorPrefix + msg.message);
            }
        }
    });

    function start(action) {
        if (!wsClient.isConnected()) {
            setStatus('Disconnected — Suspension Stopped');
            return;
        }
        if (activeAction === action) return;
        activeAction = action;
        setStatus('Active: ' + action.replace('_', ' ').toUpperCase());
        if (!wsClient.sendControl(action, bypassLimits)) {
            activeAction = null;
            clearActiveButtons();
            setStatus('Disconnected — Suspension Stopped');
        }
    }

    function stop() {
        if (!activeAction) return;
        activeAction = null;
        clearActiveButtons();
        if (wsClient.isConnected()) {
            setStatus('Status: Idle');
            wsClient.sendControl('stop');
        }
    }

    function handleTouchStart(e, action) {
        if (e.currentTarget.disabled) return;
        if (e.cancelable) e.preventDefault();
        e.currentTarget.classList.add('active');
        start(action);
    }

    function handleTouchEnd(e) {
        if (e.cancelable) e.preventDefault();
        clearActiveButtons();
        stop();
    }

    function emergencyStop() {
        activeAction = null;
        clearActiveButtons();
        setStatus('EMERGENCY STOP TRIGGERED');
        wsClient.sendEstop();
        fetch('/api/estop', { method: 'POST' })
            .then((r) => r.json())
            .then((res) => {
                setStatus('Status: ' + res.message);
            })
            .catch(() => {})
            .finally(() => {
                isBusy = false;
                syncControlsState();
            });
    }

    window.addEventListener('touchcancel', handleTouchEnd);
    window.addEventListener('mouseup', stop);
    window.addEventListener('blur', stop);
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) stop();
    });

    return {
        start,
        stop,
        emergencyStop,
        handleTouchStart,
        handleTouchEnd,
        syncControlsState,
        setStatus,
        setBusy: (busy) => {
            isBusy = busy;
            syncControlsState();
        },
        isConnected: () => wsClient.isConnected(),
        getClientId: () => wsClient.getClientId(),
        close: () => wsClient.close()
    };
}
