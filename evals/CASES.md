# Eval cases

Generated from `queries.jsonl` by `uv run python -m evals.cases`. Do not edit by hand.
Today is fixed to Thursday 2026-12-03: next weekend = Dec 11-13, this weekend = Dec 4-6.
Only the fields listed under *Expected filters* are checked for each case.

| id | tags | request | must ask? | outcome |
|---|---|---|---|---|
| c01 | understand, readme | a quiet hotel in Old Montreal under $200 with a gym for next weekend | no | results |
| c02 | understand, french | un hôtel calme dans le Vieux-Montréal avec stationnement du 11 au 13 décembre | no | results |
| c03 | understand, synonyms | Montreal, December 18 to 20: somewhere with a fitness centre and free internet, max 150 a night | no | results |
| c04 | understand, total-budget | I have $300 total for two nights in Montreal next weekend | no | results |
| c05 | understand, guests | a hotel for a family of 4 with a pool in the Plateau, next weekend | no | results |
| c06 | understand, dates | a hotel in Montreal this weekend | no | results |
| c07 | understand, dates | hotel in Montreal from December 30 to January 2 | no | results |
| c08 | understand, synonyms | I'm travelling with my dog and need a hotel in Montreal December 11 to 13 | no | results |
| c09 | understand, synonyms | wheelchair accessible hotel downtown Montreal, next weekend | no | results |
| c10 | understand, no-extras | hotel in Montreal, December 11 to 13 | no | results |
| c11 | understand, preferences | a lively hotel in the Village with good nightlife, next weekend | no | results |
| c12 | understand, dates, ambiguous-month | a hotel in Montreal from the 18th to the 20th | either | results |
| c13 | clarify, missing-dates | a quiet hotel in Montreal with a gym | yes | results |
| c14 | clarify, missing-city | a hotel with a pool for next weekend | yes | results |
| c15 | clarify, missing-both | I need a hotel | yes | results |
| c16 | clarify, neighbourhood-only | a quiet hotel in Old Montreal for next weekend | no | results |
| c17 | constraints, boundary | hotel in Old Montreal, 200 dollars max per night, with a gym, December 11 to 13 | no | results |
| c18 | constraints, no-results | a hotel in Montreal under $80 a night with a spa, next weekend | no | no_results |
| c19 | constraints, multi-amenity | a luxury hotel with a spa and a pool in Montreal next weekend | no | results |
| c20 | edge, unsupported | hotel in Montreal with an EV charger and parking, next weekend | no | results |
| c21 | edge, currency | a hotel in Montreal under 150 US dollars a night, next weekend | no | unsupported_currency |

## c01 (understand, readme)

````text
a quiet hotel in Old Montreal under $200 with a gym for next weekend
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `area`: `"Old Montreal"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `max_price_per_night`: `200`
- `required_amenities`: `["gym"]`
- `preferences`: `["quiet"]`
- `guests`: `2`
- top results in this order: mtl-001, mtl-003, mtl-002, mtl-008, mtl-017

## c02 (understand, french)

````text
un hôtel calme dans le Vieux-Montréal avec stationnement du 11 au 13 décembre
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `area`: `"Old Montreal"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `required_amenities`: `["parking"]`
- `preferences`: `["quiet"]`

## c03 (understand, synonyms)

````text
Montreal, December 18 to 20: somewhere with a fitness centre and free internet, max 150 a night
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-18"`
- `check_out`: `"2026-12-20"`
- `max_price_per_night`: `150`
- `required_amenities`: `["gym", "wifi"]`

## c04 (understand, total-budget)

````text
I have $300 total for two nights in Montreal next weekend
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `max_price_per_night`: `150`

## c05 (understand, guests)

````text
a hotel for a family of 4 with a pool in the Plateau, next weekend
````

Expected filters:

- `city`: `"Montreal"`
- `area`: `"Plateau Mont-Royal"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `guests`: `4`
- `required_amenities`: `["pool"]`

## c06 (understand, dates)

````text
a hotel in Montreal this weekend
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-04"`
- `check_out`: `"2026-12-06"`

## c07 (understand, dates)

````text
hotel in Montreal from December 30 to January 2
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-30"`
- `check_out`: `"2027-01-02"`

## c08 (understand, synonyms)

````text
I'm travelling with my dog and need a hotel in Montreal December 11 to 13
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `required_amenities`: `["pet_friendly"]`

## c09 (understand, synonyms)

````text
wheelchair accessible hotel downtown Montreal, next weekend
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `area`: `"Downtown"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `required_amenities`: `["accessible"]`

## c10 (understand, no-extras)

````text
hotel in Montreal, December 11 to 13
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `area`: `null`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `max_price_per_night`: `null`
- `required_amenities`: `[]`
- `preferences`: `[]`
- `guests`: `2`

## c11 (understand, preferences)

````text
a lively hotel in the Village with good nightlife, next weekend
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `area`: `"Village"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `preferences`: `["nightlife"]`

## c12 (understand, dates, ambiguous-month)

````text
a hotel in Montreal from the 18th to the 20th
````

Scripted answers if Claude asks: December

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-18"`
- `check_out`: `"2026-12-20"`

## c13 (clarify, missing-dates)

````text
a quiet hotel in Montreal with a gym
````

Scripted answers if Claude asks: December 11 to 13

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `required_amenities`: `["gym"]`
- `preferences`: `["quiet"]`

## c14 (clarify, missing-city)

````text
a hotel with a pool for next weekend
````

Scripted answers if Claude asks: Montreal

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `required_amenities`: `["pool"]`

## c15 (clarify, missing-both)

````text
I need a hotel
````

Scripted answers if Claude asks: Montreal, December 11 to 13 / Montreal, December 11 to 13

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`

## c16 (clarify, neighbourhood-only)

````text
a quiet hotel in Old Montreal for next weekend
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `area`: `"Old Montreal"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `preferences`: `["quiet"]`

## c17 (constraints, boundary)

````text
hotel in Old Montreal, 200 dollars max per night, with a gym, December 11 to 13
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `area`: `"Old Montreal"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `max_price_per_night`: `200`
- `required_amenities`: `["gym"]`
- results include: mtl-002

## c18 (constraints, no-results)

````text
a hotel in Montreal under $80 a night with a spa, next weekend
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `max_price_per_night`: `80`
- `required_amenities`: `["spa"]`

## c19 (constraints, multi-amenity)

````text
a luxury hotel with a spa and a pool in Montreal next weekend
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `required_amenities`: `["pool", "spa"]`
- `preferences`: `["luxury"]`
- top results in this order: mtl-007, mtl-028, mtl-010, mtl-018

## c20 (edge, unsupported)

````text
hotel in Montreal with an EV charger and parking, next weekend
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"CAD"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `required_amenities`: `["parking"]`
- unsupported requests mention: `charg`

## c21 (edge, currency)

````text
a hotel in Montreal under 150 US dollars a night, next weekend
````

Expected filters:

- `city`: `"Montreal"`
- `currency`: `"USD"`
- `check_in`: `"2026-12-11"`
- `check_out`: `"2026-12-13"`
- `max_price_per_night`: `150`
