# M3 handoff to M1

Answers to questions 5-7 in the [simulator handoff](../simulator/M1_HANDOFF.md).

## 5. Are 30 full days enough for the forecast?

**Yes.** Keep 30 complete days of history. M3 needs at least seven complete days
within that window and excludes the current simulated day from the average.

## 6. Should weekends differ from weekdays?

**Yes.** Please vary appliance usage times on weekends to make the simulated
household patterns more realistic. For example, the air conditioner could
also run on weekend afternoons.

Keep the reading format, five appliance identifiers and sampling intervals
unchanged. M3 can use the same calculations for both weekdays and weekends.

## 7. Will the tariff charge more at certain hours?

**No.** M3 uses a configurable flat demonstration rate of RM0.50/kWh at all
hours, including weekends. Saving tips focus on reducing energy consumption.
