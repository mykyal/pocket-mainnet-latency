package main

import (
    "bufio"
    "bytes"
    "context"
    "crypto/tls"
    "encoding/json"
    "fmt"
    "io"
    "net/http/httptrace"
    "net/url"
    "os"
    "sync"
    "time"

    "github.com/pokt-network/pocket-ap/domain"
    "github.com/pokt-network/pocket-ap/pocket"
    "github.com/pokt-network/pocket-ap/relay"
)

// A review prototype only. An independent worker must validate the ready
// record, block, session, status lease, schedule and every returned payload.
type workLine struct {
    RPC json.RawMessage
    Fresh bool
    Session string
    SlotNS int64
    CheckedNS int64
    Height int64
}

type lineMetrics struct {
    mu sync.Mutex
    got, wrote, dns, handshakes int
    reused, writeFailed bool
    acquired, sent, first int64
}

type observedSender struct {
    inner *pocket.HTTPSender
    url string
    times *lineMetrics
    called bool
}

// Only supplier traffic contributes to these counters. Full-node calls made
// by the signer, session source or validator must never look like reuse.
func (s *observedSender) SendStream(ctx context.Context, u string, body []byte, rt domain.RPCType) (io.ReadCloser, map[string][]string, int, error) {
    if s.called || u != s.url || rt != domain.RPCTypeJSONRPC {
        return nil, nil, 0, fmt.Errorf("research: unexpected transport")
    }
    s.called = true
    t := s.times
    start := time.Now()
    trace := &httptrace.ClientTrace{
        GotConn: func(c httptrace.GotConnInfo) {
            t.mu.Lock()
            defer t.mu.Unlock()
            t.got++
            t.reused = c.Reused
            t.acquired = time.Since(start).Nanoseconds()
        },
        DNSStart: func(httptrace.DNSStartInfo) {
            t.mu.Lock()
            defer t.mu.Unlock()
            t.dns++
        },
        TLSHandshakeDone: func(tls.ConnectionState, error) {
            t.mu.Lock()
            defer t.mu.Unlock()
            t.handshakes++
        },
        WroteRequest: func(w httptrace.WroteRequestInfo) {
            t.mu.Lock()
            defer t.mu.Unlock()
            t.wrote++
            t.writeFailed = t.writeFailed || w.Err != nil
            t.sent = time.Since(start).Nanoseconds()
        },
        GotFirstResponseByte: func() {
            t.mu.Lock()
            defer t.mu.Unlock()
            t.first = time.Since(start).Nanoseconds()
        },
    }
    r, h, code, err := s.inner.SendStream(httptrace.WithClientTrace(ctx, trace), u, body, rt)
    if err == nil && code != 200 {
        _ = r.Close()
        return nil, nil, code, fmt.Errorf("research: unexpected HTTP status")
    }
    return r, h, code, err
}

type fixedSession struct{ session *domain.Session }

func (s fixedSession) Start(context.Context) error { return fmt.Errorf("research: pinned session") }

func (s fixedSession) Session(_ context.Context, service domain.ServiceID) (*domain.Session, error) {
    if s.session.ServiceID != service {
        return nil, fmt.Errorf("research: service mismatch")
    }
    return s.session, nil
}

func researchLines(start context.Context, base *relay.Relayer, httpSender *pocket.HTTPSender, service domain.ServiceID, rt domain.RPCType) error {
    defer httpSender.CloseResearchIdle()
    session, err := base.Sessions.Session(start, service)
    if err != nil || service != "eth" || rt != domain.RPCTypeJSONRPC || session == nil || session.ID == "" {
        return fmt.Errorf("research: session unavailable")
    }
    sel, ok := base.Selector.(recSelector)
    if !ok {
        return fmt.Errorf("research: selector missing")
    }
    eps, err := sel.inner.Select(start, service, session.Endpoints, rt)
    if err != nil || len(eps) != 1 {
        return fmt.Errorf("research: need exactly one endpoint")
    }
    endpoint, ok := eps[0].URL(rt)
    u, err := url.Parse(endpoint)
    if !ok || err != nil || u.Scheme != "https" || u.Hostname() == "" || u.User != nil ||
        (u.Port() != "" && u.Port() != "443") || (u.Path != "" && u.Path != "/") ||
        u.RawQuery != "" || u.Fragment != "" {
        return fmt.Errorf("research: invalid endpoint")
    }
    operator := eps[0].Supplier
    out := json.NewEncoder(os.Stdout)
    if err := out.Encode(map[string]any{"kind":"ready","operator":operator,"url":endpoint,
        "application":session.AppAddr,"session":session.ID,"end":session.EndBlockHeight}); err != nil {
        return err
    }
    scan := bufio.NewScanner(os.Stdin)
    seen := make(map[int64]bool)
    var previous int64
    for scan.Scan() {
        var line workLine
        var req struct {
            ID int64
            Method string
            JSONRPC string
        }
        if json.Unmarshal(scan.Bytes(), &line) != nil || json.Unmarshal(line.RPC, &req) != nil ||
            len(seen) >= 16 || seen[req.ID] || req.ID < 1 || req.JSONRPC != "2.0" ||
            (req.Method != "eth_getBalance" && req.Method != "eth_getBlockByNumber" && req.Method != "eth_chainId") {
            return fmt.Errorf("research: invalid record")
        }
        now := time.Now().UnixNano()
        if line.Session != session.ID || line.Height < session.EndBlockHeight-19 ||
            line.Height > session.EndBlockHeight-5 || (len(seen)==0 && line.Height > session.EndBlockHeight-17) ||
            line.CheckedNS > now || line.CheckedNS < now-int64(12*time.Second) ||
            line.SlotNS < now-int64(100*time.Millisecond) || line.SlotNS > now ||
            (previous > 0 && line.SlotNS-previous < int64(12*time.Second)) {
            return fmt.Errorf("research: expired, late or wrong session")
        }
        previous = line.SlotNS
        seen[req.ID] = true
        if line.Fresh {
            httpSender.CloseResearchIdle()
        }
        var bodyTime, attempt time.Duration
        var result json.RawMessage
		batches := 0
		rec := &recorder{}
		m := &lineMetrics{}
		bound, err := pocket.NewResearchBoundValidator(base.Validator, session, operator, req.ID)
		if err != nil {
			return err
		}
		r := &relay.Relayer{
			Sessions: recSessions{inner: fixedSession{session}, rec: rec},
			Selector: recSelector{inner: sel.inner, rec: rec},
			Signer:   base.Signer, Validator: bound,
			StreamSender: &observedSender{inner: httpSender, url: endpoint, times: m}, MaxAttempts: 1,
		}
		call, cancel := context.WithTimeout(context.Background(), 8*time.Second)
        call = relay.WithResearchMarker(call, func(b, a time.Duration) { bodyTime, attempt = b, a })
        begin := time.Now()
        err = r.RelayStream(call, service, rt, domain.RelayInput{Method:"POST",Path:"/",Header:map[string][]string{},Body:line.RPC}, func(v *domain.RelayResult) error {
            batches++
            if batches != 1 || v.StatusCode != 200 || len(v.Body) > 1<<20 || !json.Valid(v.Body) {
                return fmt.Errorf("research: invalid reply")
            }
            result = append(result,v.Body...)
            return nil
        })
        elapsed := time.Since(begin)
        cancel()
        who, _ := rec.lastAttempt()
        if err != nil || who != operator || batches != 1 || bodyTime <= 0 || attempt < bodyTime || attempt > elapsed {
            return fmt.Errorf("research: failed attempt")
        }
        m.mu.Lock()
        record := map[string]any{"kind":"reply","id":req.ID,"response":result,
            "reused":m.reused,"connections":m.got,"writes":m.wrote,"dns_starts":m.dns,
            "tls_handshakes":m.handshakes,"acquired_ns":m.acquired,"wrote_ns":m.sent,"first_byte_ns":m.first}
        bad := m.got != 1 || m.wrote != 1 || m.writeFailed || (line.Fresh && m.reused)
        m.mu.Unlock()
        if bad {
            return fmt.Errorf("research: ambiguous connection trace")
        }
        var log bytes.Buffer
        rec.dump(&log,service,rt,elapsed)
        fmt.Fprintf(&log,"research_timing_v1 supplier=%s response_body_ns=%d attempt_ns=%d\n", who, bodyTime.Nanoseconds(), attempt.Nanoseconds())
        record["diagnostics"] = log.String()
        if err := out.Encode(record); err != nil {
            return err
        }
    }
    return scan.Err()
}
