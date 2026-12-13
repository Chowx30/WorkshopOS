from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import router, transaction


def relationship_rows(model, using, lock=False):
    rows = model._base_manager.using(using)
    return rows.select_for_update(no_key=True) if lock else rows


def validate_related_user_role(user_id, role, field, message, using):
    users = relationship_rows(get_user_model(), using, lock=True)
    if user_id is not None and not users.filter(pk=user_id, role=role).exists():
        raise ValidationError({field: message})


class RelationshipValidationMixin:
    relationship_fields = ()

    def save(self, force_insert=False, force_update=False, using=None, update_fields=None):
        using = using or router.db_for_write(type(self), instance=self)
        if update_fields is None:
            # Django implicitly skips deferred fields when saving back to the same database.
            deferred = self.get_deferred_fields() if using == self._state.db and not force_insert else set()
            proposed = {field: getattr(self, field) for field in self.relationship_fields if field not in deferred}
        else:
            update_fields = frozenset(update_fields)
            proposed = {
                field: getattr(self, field) for field in self.relationship_fields
                if field in update_fields or self._meta.get_field(field).name in update_fields
            }
        options = dict(force_insert=force_insert, force_update=force_update, using=using, update_fields=update_fields)
        if not proposed:
            return super().save(**options)

        with transaction.atomic(using=using):
            current = None
            if self.pk is not None and not force_insert:
                current = relationship_rows(type(self), using, lock=True).filter(pk=self.pk).values(*self.relationship_fields).first()
            # Validate the values that will be stored, including unchanged fields on a partial save.
            updated = {**(current or {}), **proposed}
            if current != updated:
                self.validate_relationship_change(current, updated, using)
            return super().save(**options)
