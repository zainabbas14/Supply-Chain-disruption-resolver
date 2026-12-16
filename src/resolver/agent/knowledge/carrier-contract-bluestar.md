# Carrier Contract - BlueStar Freight
doc_id: CC-BSF-2026

## Force majeure
Strikes, lockouts and extreme weather suspend BlueStar's delivery obligations. Diversion requests are
accepted at the shipper's cost.

## EDI status message format v3 (effective December 2026)
BlueStar moved status updates to a terse pipe format: STS|<shipment>|LOC=<UN/LOCODE>|RSN=<code>|ETA+<hours>H
or "<shipment> EXC <code> @<port> DLY <hours>H". Reason codes: WX weather, CGST port congestion,
CSTM customs, EQP equipment shortage, MECH mechanical, DOCS documentation, RLV rollover,
LBR labour action or strike, OK no exception. ETA+ is the added delay in hours.
