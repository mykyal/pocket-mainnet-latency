package pocket

import (
	"bytes"
	"encoding/json"
	"fmt"

	"github.com/pokt-network/pocket-ap/domain"
	"github.com/pokt-network/pocket-ap/relay"
	servicetypes "github.com/pokt-network/poktroll/x/service/types"
	sessiontypes "github.com/pokt-network/poktroll/x/session/types"
)

// ResearchBoundValidator is scoped to one scheduled JSON-RPC call. It adds
// research-specific checks without changing the ordinary client validator.
// The signed response format does not attest to the complete request bytes.
type ResearchBoundValidator struct {
	inner    relay.Validator
	expected sessiontypes.SessionHeader
	operator domain.EndpointAddr
	id       int64
}

func NewResearchBoundValidator(inner relay.Validator, session *domain.Session, operator domain.EndpointAddr, id int64) (*ResearchBoundValidator, error) {
	if inner == nil || session == nil || operator == "" || id < 1 {
		return nil, fmt.Errorf("research: missing expected response identity")
	}
	raw, ok := session.Raw.(*sessiontypes.Session)
	if !ok || raw == nil || raw.Header == nil {
		return nil, fmt.Errorf("research: missing session header")
	}
	h := raw.Header
	if h.ApplicationAddress != session.AppAddr || h.ServiceId != string(session.ServiceID) ||
		h.SessionId != session.ID || h.SessionEndBlockHeight != session.EndBlockHeight ||
		h.SessionEndBlockHeight-h.SessionStartBlockHeight != 19 || h.SessionId == "" || h.ApplicationAddress == "" || h.ServiceId != "eth" {
		return nil, fmt.Errorf("research: inconsistent pinned session")
	}
	return &ResearchBoundValidator{inner: inner, expected: *h, operator: operator, id: id}, nil
}

func (v *ResearchBoundValidator) ValidateResponse(operator domain.EndpointAddr, wire []byte) (*domain.RelayResult, error) {
	if operator != v.operator {
		return nil, fmt.Errorf("research: wrong expected operator")
	}
	// The original validator verifies the expected supplier's signature.
	result, err := v.inner.ValidateResponse(operator, wire)
	if err != nil {
		return nil, err
	}
	var resp servicetypes.RelayResponse
	if err := resp.Unmarshal(wire); err != nil {
		return nil, fmt.Errorf("research: response envelope: %w", err)
	}
	h := resp.Meta.SessionHeader
	want := &v.expected
	if h == nil || h.ApplicationAddress != want.ApplicationAddress || h.ServiceId != want.ServiceId ||
		h.SessionId != want.SessionId || h.SessionStartBlockHeight != want.SessionStartBlockHeight || h.SessionEndBlockHeight != want.SessionEndBlockHeight {
		return nil, fmt.Errorf("research: signed session header mismatch")
	}
	if len(resp.Payload) == 0 {
		return nil, fmt.Errorf("research: empty signed response payload")
	}
	// With a payload hash the signature covers the hash instead of the body.
	// Recompute using the chain's own hash routine; do not guess its algorithm.
	// Legacy responses without a hash sign the full payload instead.
	if resp.PayloadHash != nil {
		signedHash := append([]byte(nil), resp.PayloadHash...)
		if err := resp.UpdatePayloadHash(); err != nil || len(signedHash) == 0 || !bytes.Equal(signedHash, resp.PayloadHash) {
			return nil, fmt.Errorf("research: signed payload hash mismatch")
		}
	}
	var reply struct {
		JSONRPC string `json:"jsonrpc"`
		ID      int64  `json:"id"`
	}
	if result == nil || result.StatusCode != 200 || json.Unmarshal(result.Body, &reply) != nil || reply.JSONRPC != "2.0" || reply.ID != v.id {
		return nil, fmt.Errorf("research: signed JSON-RPC response identity mismatch")
	}
	return result, nil
}
