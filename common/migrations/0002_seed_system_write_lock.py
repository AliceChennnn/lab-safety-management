from django.db import migrations


def seed_system_write_lock(apps, schema_editor):
    SystemWriteLock = apps.get_model("common", "SystemWriteLock")
    SystemWriteLock.objects.using(schema_editor.connection.alias).get_or_create(pk=1)


class Migration(migrations.Migration):
    dependencies = [("common", "0001_initial")]

    operations = [
        # 回退数据迁移时保留锁记录，直到回退模型迁移。
        migrations.RunPython(seed_system_write_lock, migrations.RunPython.noop),
    ]
