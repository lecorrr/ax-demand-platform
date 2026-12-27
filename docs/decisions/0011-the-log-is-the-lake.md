# 11. In a bucket, a night counts when its manifest has a number

2026-12-27

On a disk a night appears when its folder gets its name, and a lock keeps two landings apart. A bucket
has neither. Its folders are only names with a slash in them, and a lock of the operating system ends
where the computer ends. Yet a second computer is half the reason to have a bucket.

**Decision.** Cloud Storage can be asked to make an object only if there is none of its name, and of two
that ask at the same moment one is refused. So the files of a night go up first, under names that hold
their hash. Then the manifest takes the next number in a log: `ax/log/00007.json` is the seventh night of
AX. From then on the night is there, and before that nobody knows of it. Whoever finds the number taken
fetches the night that took it and goes on from there.

The account that lands may make objects and read them. It has no right to replace or delete one, so the
promise does not depend on the code alone.

dbt reads a copy in `data/lake`, and every landing begins by making it equal to the log. A copy that is
behind gets the missing nights. One that is ahead, because it is older than the bucket, sends them. If
the two went different ways nothing is done, and a person says which one is the lake.

What else was looked at:

- **A manifest for each night, without a number.** A landing that slept through a night could still put
  its own beside the later one, and the changes between them would be missed or read twice.
- **An object as a lock.** A computer that dies with it keeps the others out until somebody declares it
  dead, and one that was only asleep goes on writing.
- **A bucket with real folders**, which can be renamed in one step. It is one special kind of bucket,
  and two landings would still have to be told apart.

**Consequences.** Any number of computers may land into one lake, and each night is there once. What a
landing that was cut off has sent stays there unread. Every build compares the bucket with the copy, so
it needs an answer from Google as the landing does. To take a night away needs a person with more rights,
and the gap in the log shows it.
