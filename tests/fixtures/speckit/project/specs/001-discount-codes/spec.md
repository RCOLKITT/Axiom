# Feature Specification: Discount Codes

**Feature Branch**: `001-discount-codes`

**Created**: 2026-11-02

**Status**: Draft

**Input**: User description: "Shoppers can apply a percentage discount code at checkout"

## User Scenarios & Testing *(mandatory)*

<!--
  IMPORTANT: User stories should be PRIORITIZED as user journeys ordered by importance.
  1. **Given** a comment, **When** it is read, **Then** it is ignored
-->

### User Story 1 - Apply a discount code (Priority: P1)

A shopper enters a code at checkout and sees the reduced total.

**Why this priority**: Without it there is no feature.

**Independent Test**: Enter a valid code on a basket and check the total.

**Acceptance Scenarios**:

1. **Given** a basket totalling 80.00, **When** a 25 percent code is applied, **Then** the total is 60.00
2. **Given** a basket, **When** a code above 100 percent is applied, **Then** the code is rejected

---

### User Story 2 - Show the saving (Priority: P2)

The shopper sees how much the code saved.

**Why this priority**: It builds trust in the code.

**Independent Test**: Apply a code and read the saving line.

**Acceptance Scenarios**:

1. **Given** a discounted basket, **When** the summary is shown, **Then** the saving is listed as a positive amount

---

### Edge Cases

- What happens when the basket is empty?

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST reduce the total by the code's percentage
- **FR-002**: System MUST reject a percentage outside 0 to 100
- **FR-003**: System MUST keep discounts for [NEEDS CLARIFICATION: retention period not specified]

### Key Entities *(include if feature involves data)*

- **Discount code**: A percentage and an expiry date

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Shoppers can apply a code in under 10 seconds
