-- An owner is also a person: someone who refunds, agrees at the till with a PIN, and is named in "Who did what".
alter table identity.memberships drop constraint memberships_check;
do $$
declare
  each record;
  person uuid;
begin
  for each in select m.user_id, m.restaurant_id, u.name from identity.memberships m join identity.users u on u.id = m.user_id where m.kind = 'owner' loop
    person := gen_random_uuid();
    insert into identity.people (id, restaurant_id, name, title) values (person, each.restaurant_id, left(each.name, 60), 'Owner');
    update identity.memberships set person_id = person where user_id = each.user_id and restaurant_id = each.restaurant_id;
  end loop;
end $$;
alter table identity.memberships alter person_id set not null;
create unique index one_membership_each on identity.memberships (person_id) where ended_at is null;
