-- The night of the last build that came to its end, and no row while one is under way. It is kept in this
-- book because it means nothing without the incidents: a book that was begun anew cannot say what the
-- checks have found in the present tables, and so it knows of no finished build either.
create table finished_build (
    only_one integer primary key check (only_one = 1),
    night text not null
);
