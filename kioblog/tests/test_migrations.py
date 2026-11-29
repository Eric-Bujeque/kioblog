"""Proves migrations 0007 and 0009 are safe to run against a database that
already has duplicate Post/Category slugs - the exact situation an existing
installation upgrading past them is in, and the one a plain
`AlterField(unique=True)` would fail on.

Builds real duplicate rows against the pre-migration schema (which has no
constraint to stop them), then migrates forward and asserts every row
survives with a unique slug. This exercises the actual migrations, not a
reimplementation of them.

The Category tests below also carry deduplicate_slugs's edge-case coverage
(an already-taken target slug, truncation to stay within max_length) that
used to live in a standalone test_slugs.py, unit-testing the helper against
Category as a convenient fixture - "convenient" specifically because it was
the one slugged model still unconstrained. Migration 0009 removes that, so
there is no longer any model the ORM will let collide outside a reversed
migration state like this one.
"""

import contextlib
import importlib
import io
import subprocess
import sys
from unittest.mock import MagicMock

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from kioblog import models
from kioblog.slugs import deduplicate_slugs


class DeduplicatePostSlugsMigrationTests(TransactionTestCase):
    # A plain TestCase wraps each test in one atomic transaction; reversing a
    # migration needs to toggle SQLite's foreign_keys pragma, which SQLite
    # refuses to do mid-transaction. TransactionTestCase runs without that
    # wrapper (resetting the database by truncation between tests instead).
    migrate_from = ("kioblog", "0006_post_content_markdownx")
    migrate_to = ("kioblog", "0007_enforce_unique_post_slugs")

    def setUp(self) -> None:
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])

        old_apps = executor.loader.project_state([self.migrate_from]).apps
        User = old_apps.get_model("auth", "User")
        Category = old_apps.get_model("kioblog", "Category")
        Post = old_apps.get_model("kioblog", "Post")

        user = User.objects.create(username="migrationtestuser")
        category = Category.objects.create(title="cat", slug="cat")
        # Three posts already sharing a slug, plus an unrelated one that must
        # be left alone - all only possible because 0006 has no constraint.
        self.first = Post.objects.create(title="A", content="x", user=user, category=category, slug="dup")
        self.second = Post.objects.create(title="B", content="x", user=user, category=category, slug="dup")
        self.third = Post.objects.create(title="C", content="x", user=user, category=category, slug="dup")
        self.unrelated = Post.objects.create(title="D", content="x", user=user, category=category, slug="fine")
        # Case variants that must survive untouched: this test suite runs on
        # SQLite, a case-sensitive backend, so the migration's own
        # fold=(vendor == "mysql") should resolve to False here and leave
        # both alone - the real unique index accepts them both as-is.
        self.case_first = Post.objects.create(title="E", content="x", user=user, category=category, slug="Foo")
        self.case_second = Post.objects.create(title="F", content="x", user=user, category=category, slug="foo")

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([self.migrate_to])
        self.new_apps = executor.loader.project_state([self.migrate_to]).apps

    def tearDown(self) -> None:
        # Leave the test database on the newest migration for every other
        # test in the suite, regardless of how this one finishes.
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_collisions_are_renamed_keeping_the_first_by_id(self) -> None:
        Post = self.new_apps.get_model("kioblog", "Post")
        self.assertEqual(Post.objects.get(pk=self.first.pk).slug, "dup")
        self.assertEqual(Post.objects.get(pk=self.second.pk).slug, "dup-2")
        self.assertEqual(Post.objects.get(pk=self.third.pk).slug, "dup-3")

    def test_unrelated_slug_is_untouched(self) -> None:
        Post = self.new_apps.get_model("kioblog", "Post")
        self.assertEqual(Post.objects.get(pk=self.unrelated.pk).slug, "fine")

    def test_every_row_survives_with_a_distinct_slug(self) -> None:
        Post = self.new_apps.get_model("kioblog", "Post")
        slugs = list(Post.objects.values_list("slug", flat=True))
        self.assertEqual(len(slugs), 6)
        self.assertEqual(len(slugs), len(set(slugs)))

    def test_case_variants_are_left_alone_on_a_case_sensitive_backend(self) -> None:
        # The migration's own vendor check, not a passed-in flag, is what
        # decides fold here - this test's real connection is SQLite, so it
        # should resolve to False and leave both alone.
        Post = self.new_apps.get_model("kioblog", "Post")
        self.assertEqual(Post.objects.get(pk=self.case_first.pk).slug, "Foo")
        self.assertEqual(Post.objects.get(pk=self.case_second.pk).slug, "foo")


class PostSlugFoldSettingOverrideMigrationTests(TransactionTestCase):
    # Copilot finding: the migration's own docstring used to tell an
    # installation on a non-default MySQL collation to "pass fold=False" -
    # advice that was never actually actionable, since the migration's own
    # RunPython callback is what supplies that argument, not the consumer.
    # KIOBLOG_SLUG_FOLD is the real, working escape hatch; this proves it
    # actually overrides the vendor guess rather than just being documented.
    #
    # Separate class, not a method added to DeduplicatePostSlugsMigrationTests
    # above: KIOBLOG_SLUG_FOLD must be set before the migration itself runs,
    # so this needs the migrate step inside the (overridden-settings) test
    # method, not in a shared setUp that runs before any per-test override.
    migrate_from = ("kioblog", "0006_post_content_markdownx")
    migrate_to = ("kioblog", "0007_enforce_unique_post_slugs")

    def tearDown(self) -> None:
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    @override_settings(KIOBLOG_SLUG_FOLD=True)
    def test_setting_true_forces_folding_even_on_a_case_sensitive_backend(self) -> None:
        # This repo's real connection is SQLite - the migration's own vendor
        # check alone would resolve to False here, same as every other test
        # in this file. Forcing True via the setting must still fold "Foo"
        # and "foo" together, proving the override actually reaches
        # deduplicate_slugs and isn't shadowed by the vendor check.
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])

        old_apps = executor.loader.project_state([self.migrate_from]).apps
        User = old_apps.get_model("auth", "User")
        Category = old_apps.get_model("kioblog", "Category")
        Post = old_apps.get_model("kioblog", "Post")
        user = User.objects.create(username="foldsettingtestuser")
        category = Category.objects.create(title="cat", slug="fold-setting-cat")
        case_first = Post.objects.create(title="E", content="x", user=user, category=category, slug="Foo")
        case_second = Post.objects.create(title="F", content="x", user=user, category=category, slug="foo")

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([self.migrate_to])

        new_apps = executor.loader.project_state([self.migrate_to]).apps
        Post = new_apps.get_model("kioblog", "Post")
        self.assertEqual(Post.objects.get(pk=case_first.pk).slug, "Foo")
        self.assertEqual(Post.objects.get(pk=case_second.pk).slug, "foo-2")


class PostUpdatedFieldStateTests(SimpleTestCase):
    def test_does_not_persist_its_one_off_backfill_default(self) -> None:
        # Without preserve_default=False, the timezone.now default used to
        # backfill existing rows gets baked into the ongoing migration state
        # even though Post.updated has none (only auto_now=True) - confirmed
        # with `makemigrations --check --dry-run`, which then proposes a
        # no-op AlterField purely to reconcile that phantom default away.
        module = importlib.import_module("kioblog.migrations.0008_post_updated")
        add_field = module.Migration.operations[0]
        self.assertFalse(add_field.preserve_default)


class PostUpdatedBackfillMigrationTests(TransactionTestCase):
    # TransactionTestCase, not TestCase, for the same reason as the classes
    # above: reversing a migration needs SQLite's foreign_keys pragma
    # toggled, which it refuses mid-transaction.
    migrate_from = ("kioblog", "0007_enforce_unique_post_slugs")
    migrate_to = ("kioblog", "0008_post_updated")

    def setUp(self) -> None:
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])

        old_apps = executor.loader.project_state([self.migrate_from]).apps
        User = old_apps.get_model("auth", "User")
        Category = old_apps.get_model("kioblog", "Category")
        Post = old_apps.get_model("kioblog", "Post")

        user = User.objects.create(username="migrationtestuser")
        category = Category.objects.create(title="cat", slug="cat")
        # An old post, "published" long before this migration ever runs -
        # the field this migration is retrofitting doesn't exist yet at 0007.
        self.old_published = timezone.now() - timezone.timedelta(days=365)
        self.post = Post.objects.create(
            title="old post", content="x", user=user, category=category, slug="s", published=self.old_published
        )

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([self.migrate_to])
        self.new_apps = executor.loader.project_state([self.migrate_to]).apps

    def tearDown(self) -> None:
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_backfills_updated_from_published_not_the_deploy_moment(self) -> None:
        # Left at the AddField's own default, every pre-existing post would
        # report "updated" at the moment this migration ran - exactly what
        # PostSitemap.lastmod (sitemap.py) exists to not do, and a likely
        # one-time mass recrawl trigger for a site upgrading kioblog.
        Post = self.new_apps.get_model("kioblog", "Post")
        post = Post.objects.get(pk=self.post.pk)
        self.assertEqual(post.updated, self.old_published)

    def test_a_real_save_after_the_migration_still_moves_it(self) -> None:
        # Confirms auto_now itself is intact after the backfill overwrites
        # its one-off default - this migration's RunPython uses .update(),
        # which bypasses save()/auto_now entirely, so it's worth confirming
        # the field still behaves normally once code starts touching it.
        Post = self.new_apps.get_model("kioblog", "Post")
        post = Post.objects.get(pk=self.post.pk)
        post.title = "edited"
        post.save()
        post.refresh_from_db()
        self.assertGreater(post.updated, self.old_published)


class DeduplicateCategorySlugsMigrationTests(TransactionTestCase):
    migrate_from = ("kioblog", "0008_post_updated")
    migrate_to = ("kioblog", "0009_enforce_unique_category_slugs")

    def setUp(self) -> None:
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])

        old_apps = executor.loader.project_state([self.migrate_from]).apps
        Category = old_apps.get_model("kioblog", "Category")

        # Three categories already sharing a slug, plus an unrelated one that
        # must be left alone - all only possible because 0008 has no
        # constraint on Category.slug yet.
        self.first = Category.objects.create(title="A", slug="dup")
        self.second = Category.objects.create(title="B", slug="dup")
        self.third = Category.objects.create(title="C", slug="dup")
        self.unrelated = Category.objects.create(title="D", slug="fine")
        # "dup" colliding would naturally rename to "dup-2" - except that's
        # already someone else's real slug. Every model but Category was
        # already unique by the time this test was written, which is why
        # this scenario (and the one below) live here rather than as a
        # lighter unit test - after this migration there is no slugged model
        # left the ORM will let collide outside a reversed migration state.
        self.taken = Category.objects.create(title="Taken", slug="dup-2")

        max_length = Category._meta.get_field("slug").max_length
        long_slug = "x" * max_length
        self.long_first = Category.objects.create(title="Long A", slug=long_slug)
        self.long_second = Category.objects.create(title="Long B", slug=long_slug)
        # "Foo"/"foo": distinct Python strings, so the pre-0009 schema (no
        # constraint yet) accepts both - but a case-insensitive collation
        # (MySQL's default, for one) would treat them as the same value for
        # a unique index. Also moved here from the old test_slugs.py: with
        # Category constrained too, there's no model left the ORM will let
        # collide outside a reversed migration state like this one.
        self.case_first = Category.objects.create(title="Case A", slug="Foo")
        self.case_second = Category.objects.create(title="Case B", slug="foo")
        # Same reasoning, for an accent-insensitive collation instead of a
        # case-insensitive one (MySQL's `*_ai_ci` family).
        self.accent_first = Category.objects.create(title="Accent A", slug="café")
        self.accent_second = Category.objects.create(title="Accent B", slug="cafe")

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([self.migrate_to])
        self.new_apps = executor.loader.project_state([self.migrate_to]).apps
        self.max_length = max_length

    def tearDown(self) -> None:
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_collisions_are_renamed_keeping_the_first_by_id(self) -> None:
        Category = self.new_apps.get_model("kioblog", "Category")
        self.assertEqual(Category.objects.get(pk=self.first.pk).slug, "dup")
        self.assertEqual(Category.objects.get(pk=self.second.pk).slug, "dup-3")
        self.assertEqual(Category.objects.get(pk=self.third.pk).slug, "dup-4")

    def test_never_renames_onto_an_already_taken_slug(self) -> None:
        Category = self.new_apps.get_model("kioblog", "Category")
        self.assertEqual(Category.objects.get(pk=self.taken.pk).slug, "dup-2")

    def test_truncates_to_stay_within_max_length(self) -> None:
        Category = self.new_apps.get_model("kioblog", "Category")
        self.assertEqual(Category.objects.get(pk=self.long_first.pk).slug, "x" * self.max_length)
        renamed = Category.objects.get(pk=self.long_second.pk).slug
        self.assertEqual(renamed, f"{'x' * (self.max_length - 2)}-2")
        self.assertLessEqual(len(renamed), self.max_length)

    def test_unrelated_slug_is_untouched(self) -> None:
        Category = self.new_apps.get_model("kioblog", "Category")
        self.assertEqual(Category.objects.get(pk=self.unrelated.pk).slug, "fine")

    def test_case_variants_are_left_alone_on_a_case_sensitive_backend(self) -> None:
        # The migration's own vendor check, not a passed-in flag, is what
        # decides fold here - this test's real connection is SQLite, so it
        # should resolve to False and leave both alone. Mirrors 0007's own
        # test_case_variants_are_left_alone_on_a_case_sensitive_backend for
        # Post.
        Category = self.new_apps.get_model("kioblog", "Category")
        self.assertEqual(Category.objects.get(pk=self.case_first.pk).slug, "Foo")
        self.assertEqual(Category.objects.get(pk=self.case_second.pk).slug, "foo")

    def test_accent_variants_are_left_alone_on_a_case_sensitive_backend(self) -> None:
        Category = self.new_apps.get_model("kioblog", "Category")
        self.assertEqual(Category.objects.get(pk=self.accent_first.pk).slug, "café")
        self.assertEqual(Category.objects.get(pk=self.accent_second.pk).slug, "cafe")

    def test_every_row_survives_with_a_distinct_slug(self) -> None:
        Category = self.new_apps.get_model("kioblog", "Category")
        slugs = list(Category.objects.values_list("slug", flat=True))
        self.assertEqual(len(slugs), 11)
        self.assertEqual(len(slugs), len(set(slugs)))


class CategorySlugFoldSettingOverrideMigrationTests(TransactionTestCase):
    # Mirrors PostSlugFoldSettingOverrideMigrationTests above, for 0009.
    # Copilot finding, real: 0009 never read KIOBLOG_SLUG_FOLD at all before
    # this fix - an installation that set it to override 0007's vendor-only
    # guess for Post.slug had no way to do the same for Category.slug, even
    # though both migrations exist for exactly the same reason.
    migrate_from = ("kioblog", "0008_post_updated")
    migrate_to = ("kioblog", "0009_enforce_unique_category_slugs")

    def tearDown(self) -> None:
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    @override_settings(KIOBLOG_SLUG_FOLD=True)
    def test_setting_true_forces_folding_even_on_a_case_sensitive_backend(self) -> None:
        # This repo's real connection is SQLite - the migration's own vendor
        # check alone would resolve to False here. Forcing True via the
        # setting must still fold "Foo" and "foo" together, proving the
        # override actually reaches deduplicate_slugs for Category too.
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])

        old_apps = executor.loader.project_state([self.migrate_from]).apps
        Category = old_apps.get_model("kioblog", "Category")
        case_first = Category.objects.create(title="Case A", slug="Foo")
        case_second = Category.objects.create(title="Case B", slug="foo")

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([self.migrate_to])

        new_apps = executor.loader.project_state([self.migrate_to]).apps
        Category = new_apps.get_model("kioblog", "Category")
        self.assertEqual(Category.objects.get(pk=case_first.pk).slug, "Foo")
        self.assertEqual(Category.objects.get(pk=case_second.pk).slug, "foo-2")


class DeduplicateSlugsUsingParameterTests(SimpleTestCase):
    def test_using_is_threaded_to_the_manager_and_save(self) -> None:
        # A true cross-database check needs a second configured alias with
        # its own test database, which this repo's dev settings don't set up
        # - this instead proves the wiring itself: `using` reaches both the
        # query and the write, which is what actually fixes reading/writing
        # the "default" alias regardless of which connection is migrating.
        # No real model needed (nothing here touches the database), which is
        # also why this doesn't need Category as a fixture the way the
        # collision scenarios above do.
        #
        # Two rows sharing a slug, not an empty queryset: an empty one never
        # reaches obj.save() at all, so it could only prove `using` reaches
        # the *read* - a regression that dropped `using=using` from the
        # write would still have passed this test.
        first = MagicMock(slug="dup")
        second = MagicMock(slug="dup")
        fake_model = MagicMock()
        fake_model.objects.using.return_value.only.return_value.order_by.return_value = [first, second]
        fake_model._meta.get_field.return_value.max_length = 200

        deduplicate_slugs(fake_model, using="replica")

        fake_model.objects.using.assert_called_once_with("replica")
        second.save.assert_called_once_with(using="replica", update_fields=["slug"])

    def test_fold_true_treats_case_and_accent_variants_as_colliding(self) -> None:
        # Both real migration tests above run against this repo's own SQLite
        # connection, which always resolves the migrations' own
        # fold=(vendor == "mysql") to False - neither one ever actually
        # exercises fold=True causing a rename. This is that coverage,
        # ported from the old test_slugs.py (deleted once Category itself
        # became constrained, so it could no longer create real colliding
        # rows via the ORM to prove this against).
        foo = MagicMock(slug="Foo")
        foo2 = MagicMock(slug="foo")
        cafe_accented = MagicMock(slug="café")
        cafe_plain = MagicMock(slug="cafe")
        fake_model = MagicMock()
        rows = [foo, foo2, cafe_accented, cafe_plain]
        fake_model.objects.using.return_value = fake_model.objects
        fake_model.objects.only.return_value.order_by.return_value = rows
        fake_model._meta.get_field.return_value.max_length = 200

        deduplicate_slugs(fake_model, fold=True)

        foo2.save.assert_called_once_with(using=None, update_fields=["slug"])
        self.assertEqual(foo2.slug, "foo-2")
        cafe_plain.save.assert_called_once_with(using=None, update_fields=["slug"])
        self.assertEqual(cafe_plain.slug, "cafe-2")
        foo.save.assert_not_called()
        cafe_accented.save.assert_not_called()

    def test_fold_false_leaves_case_and_accent_variants_untouched(self) -> None:
        foo = MagicMock(slug="Foo")
        foo2 = MagicMock(slug="foo")
        cafe_accented = MagicMock(slug="café")
        cafe_plain = MagicMock(slug="cafe")
        fake_model = MagicMock()
        rows = [foo, foo2, cafe_accented, cafe_plain]
        fake_model.objects.using.return_value = fake_model.objects
        fake_model.objects.only.return_value.order_by.return_value = rows
        fake_model._meta.get_field.return_value.max_length = 200

        deduplicate_slugs(fake_model, fold=False)

        foo.save.assert_not_called()
        foo2.save.assert_not_called()
        cafe_accented.save.assert_not_called()
        cafe_plain.save.assert_not_called()

    def test_default_is_fold_false_the_safe_non_destructive_choice(self) -> None:
        # Copilot finding, real: the two tests above always pass fold=
        # explicitly, so neither actually proves what the *default* itself
        # does - a future change to that default (back to the original,
        # backwards fold=True) could silently reintroduce destructive
        # folding on every uncovered call site without failing either one.
        # This is that coverage, ported from the old test_slugs.py (deleted
        # once Category itself became constrained) rather than dropped along
        # with it.
        foo = MagicMock(slug="Foo")
        foo2 = MagicMock(slug="foo")
        cafe_accented = MagicMock(slug="café")
        cafe_plain = MagicMock(slug="cafe")
        fake_model = MagicMock()
        rows = [foo, foo2, cafe_accented, cafe_plain]
        fake_model.objects.using.return_value = fake_model.objects
        fake_model.objects.only.return_value.order_by.return_value = rows
        fake_model._meta.get_field.return_value.max_length = 200

        deduplicate_slugs(fake_model)

        foo.save.assert_not_called()
        foo2.save.assert_not_called()
        cafe_accented.save.assert_not_called()
        cafe_plain.save.assert_not_called()


class CategoryTagDefaultOrderingMigrationTests(TransactionTestCase):
    # Unlike 0007/0009/0011, this migration's own operation (AlterModelOptions)
    # never touches the database schema - ordering is Meta-only. Still
    # TransactionTestCase, matching every other class in this file, so
    # reversing it in tearDown behaves the same way as the rest of the suite.
    #
    # Copilot flagged that test_models.py's ordering tests
    # (test_category_default_ordering_is_by_title and friends) only check
    # the live, already-migrated models.Category/models.Tag - they'd still
    # pass even if 0010 omitted or misstated an AlterModelOptions operation,
    # since nothing exercises the migration transition itself. These do.
    migrate_from = ("kioblog", "0009_enforce_unique_category_slugs")
    migrate_to = ("kioblog", "0010_category_tag_default_ordering")

    def setUp(self) -> None:
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        self.old_apps = executor.loader.project_state([self.migrate_from]).apps

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([self.migrate_to])
        self.new_apps = executor.loader.project_state([self.migrate_to]).apps

    def tearDown(self) -> None:
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_category_has_no_ordering_before_the_migration(self) -> None:
        Category = self.old_apps.get_model("kioblog", "Category")
        self.assertEqual(Category._meta.ordering, [])

    def test_category_ordering_is_title_then_id_after_the_migration(self) -> None:
        Category = self.new_apps.get_model("kioblog", "Category")
        self.assertEqual(Category._meta.ordering, ["title", "id"])

    def test_tag_has_no_ordering_before_the_migration(self) -> None:
        Tag = self.old_apps.get_model("kioblog", "Tag")
        self.assertEqual(Tag._meta.ordering, [])

    def test_tag_ordering_is_title_then_id_after_the_migration(self) -> None:
        Tag = self.new_apps.get_model("kioblog", "Tag")
        self.assertEqual(Tag._meta.ordering, ["title", "id"])


class DeleteCommentMigrationTests(TransactionTestCase):
    # TransactionTestCase, not TestCase, for the same reason as the classes
    # above: reversing a migration needs SQLite's foreign_keys pragma
    # toggled, which it refuses mid-transaction.
    migrate_from = ("kioblog", "0010_category_tag_default_ordering")
    migrate_to = ("kioblog", "0011_delete_comment")

    def tearDown(self) -> None:
        # Leave the database on the newest migration regardless of which
        # test ran or how it finished. The current kioblog.models no longer
        # has a Comment class at all (this PR removes it), so a leftover row
        # from the "refuses" test has to be reached through the model as it
        # exists at whatever migration state got left behind, not imported
        # directly - 0011 cannot apply while one exists.
        executor = MigrationExecutor(connection)
        current_apps = executor.loader.project_state(list(executor.loader.applied_migrations)).apps
        try:
            Comment = current_apps.get_model("kioblog", "Comment")
        except LookupError:
            pass  # already past 0011 - nothing to clean up
        else:
            Comment.objects.all().delete()
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_refuses_to_migrate_if_a_comment_row_exists(self) -> None:
        # Comment was registered in the admin, so a staff user could have
        # created rows through Django's generic CRUD with no public form
        # involved at all - nothing in kioblog's own code proves an existing
        # installation's table is actually empty.
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])

        old_apps = executor.loader.project_state([self.migrate_from]).apps
        User = old_apps.get_model("auth", "User")
        Category = old_apps.get_model("kioblog", "Category")
        Post = old_apps.get_model("kioblog", "Post")
        Comment = old_apps.get_model("kioblog", "Comment")

        user = User.objects.create(username="migrationtestuser")
        category = Category.objects.create(title="cat", slug="cat")
        post = Post.objects.create(title="T", content="x", user=user, category=category, slug="s")
        comment = Comment.objects.create(username="commenter", content="hi", post=post, email="a@b.com")

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        with self.assertRaises(RuntimeError) as cm:
            executor.migrate([self.migrate_to])

        # The error is the only recovery guidance an operator sees, and by
        # the time they read it the installed kioblog no longer has a
        # Comment model for ORM-based advice (dumpdata, a shell import) to
        # work against - it has to name the real table so a database-level
        # tool can still find it.
        self.assertIn("kioblog_comment", str(cm.exception))

        # Copilot finding, real: everything above only proved 0011 wasn't
        # *recorded* as applied - not that the row this whole guard exists
        # to protect actually survived. A regression that deleted it before
        # raising would still pass every assertion above; tearDown() would
        # then quietly hide the data loss by cleaning up whatever's left.
        # Queried through the same historical Comment (not the live model,
        # which this installed version no longer has), against the same
        # alias the migration itself checked.
        self.assertTrue(Comment.objects.using(connection.alias).filter(pk=comment.pk).exists())

        # The migration's own transaction rolled back, so 0011 was never
        # recorded as applied.
        executor = MigrationExecutor(connection)
        self.assertNotIn(self.migrate_to, executor.loader.applied_migrations)

    def test_migrates_cleanly_when_no_comments_exist(self) -> None:
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([self.migrate_to])  # must not raise

        new_apps = executor.loader.project_state([self.migrate_to]).apps
        with self.assertRaises(LookupError):
            new_apps.get_model("kioblog", "Comment")

        # The check above only proves the migration *state* no longer has a
        # Comment model - it says nothing about whether DeleteModel actually
        # dropped the table. An accidentally no-op or state-only deletion
        # would pass it just as well while leaving kioblog_comment sitting in
        # deployed databases, so this asks the database directly too.
        self.assertNotIn("kioblog_comment", connection.introspection.table_names())

    def test_successful_migration_prints_the_race_window_caution(self) -> None:
        # Copilot finding: the module docstring documents the TOCTOU race
        # (count() isn't locked against a concurrent writer), but that was
        # only ever visible to someone reading this file - not to whoever
        # actually runs `migrate` and watches the preflight check pass. This
        # proves the caution is printed on exactly that path, not just
        # written down somewhere a successful run never surfaces.
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            executor.migrate([self.migrate_to])

        self.assertIn("not locked against a concurrent writer", buffer.getvalue())
        self.assertIn("maintenance window", buffer.getvalue())


class RefuseIfCommentsExistUsingParameterTests(SimpleTestCase):
    # Copilot finding, real: every test above only ever runs against this
    # repo's own "default" connection - nothing proves
    # refuse_if_comments_exist actually checks the alias schema_editor
    # names, rather than silently defaulting to "default", on a real
    # multi-database installation. Mirrors
    # DeduplicateSlugsUsingParameterTests' own using-wiring test elsewhere
    # in this file: no second real database needed to prove the wiring
    # itself reaches the query, just mocks standing in for `apps` and
    # `schema_editor`.
    def test_using_reaches_the_count_query(self) -> None:
        module = importlib.import_module("kioblog.migrations.0011_delete_comment")
        fake_manager = MagicMock()
        fake_manager.using.return_value.count.return_value = 0
        fake_apps = MagicMock()
        fake_apps.get_model.return_value.objects = fake_manager
        fake_schema_editor = MagicMock()
        fake_schema_editor.connection.alias = "replica"

        module.refuse_if_comments_exist(fake_apps, fake_schema_editor)

        fake_manager.using.assert_called_once_with("replica")


class MigrationConsistencyTests(TestCase):
    def test_post_image_deconstructs_to_callable(self) -> None:
        _, _, _, kwargs = models.Post._meta.get_field("image").deconstruct()
        self.assertIs(kwargs["upload_to"], models.post_image_upload_to)

    def test_no_pending_migrations_with_default_upload_to(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        call_command("makemigrations", "kioblog", "--check", "--dry-run", stdout=out, stderr=err)
        self.assertEqual(err.getvalue(), "")

    @override_settings(UPLOAD_TO="otro_valor")
    def test_no_pending_migrations_with_custom_upload_to(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        call_command("makemigrations", "kioblog", "--check", "--dry-run", stdout=out, stderr=err)
        self.assertEqual(err.getvalue(), "")

    def test_no_pending_migrations_when_host_sets_upload_to_before_import(self) -> None:
        script = (
            "import django; "
            "from django.conf import settings; "
            "from kioblogdev import settings as dev_settings; "
            "cfg = {k: getattr(dev_settings, k) for k in dir(dev_settings) if k.isupper()}; "
            "cfg['UPLOAD_TO'] = 'otro_valor'; "
            "settings.configure(**cfg); "
            "django.setup(); "
            "from django.core.management import call_command; "
            "call_command('makemigrations', 'kioblog', '--check', '--dry-run')"
        )
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    def test_page_table_is_not_present(self) -> None:
        self.assertNotIn("kioblog_page", connection.introspection.table_names())


class DeletePageMigrationTests(TransactionTestCase):
    migrate_from = ("kioblog", "0011_delete_comment")
    migrate_to = ("kioblog", "0012_delete_page_and_post_image_upload_to")

    def tearDown(self) -> None:
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_migration_0012_drops_page_table(self) -> None:
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        self.assertIn("kioblog_page", connection.introspection.table_names())

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([self.migrate_to])
        self.assertNotIn("kioblog_page", connection.introspection.table_names())
