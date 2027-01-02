-- A manager agreed that dishes come off a printed bill. The bill may be lower by this much, and nobody asks a second time.
alter table billing.bill_numbers add column agreed_off bigint not null default 0 check (agreed_off >= 0);
