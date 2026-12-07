from unittest.mock import patch

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged
from odoo.tools import mod10r


@tagged("post_install", "-at_install")
class TestReconcileQrAnalytic(TransactionCase):
    """A QR payment booked automatically on its product gets the analytic
    distribution of the distribution models, also when the write-off button
    of the product has a distribution of its own (set by hand, not updated
    with the models)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.income_account = cls.env["account.account"].create(
            {"code": "QRA.1", "name": "QR gift income", "account_type": "income"}
        )
        cls.button_account = cls.env["account.account"].create(
            {"code": "QRA.2", "name": "QR gift button", "account_type": "income"}
        )
        cls.product = cls.env["product.product"].create({"name": "QR gift"})
        cls.product.property_account_income_id = cls.income_account
        plan = cls.env["account.analytic.plan"].create({"name": "QR allocation"})
        cls.old_analytic, cls.analytic = cls.env["account.analytic.account"].create(
            [
                {"name": "QR former allocation", "plan_id": plan.id},
                {"name": "QR allocation and fund", "plan_id": plan.id},
            ]
        )
        cls.env["account.analytic.distribution.model"].create(
            {
                "product_id": cls.product.id,
                "analytic_distribution": {str(cls.analytic.id): 100},
                "company_id": cls.company.id,
            }
        )
        cls.partner = cls.env["res.partner"].create(
            {"name": "QR donor", "ref": "9993623"}
        )
        cls.journal = cls.env["account.journal"].create(
            {"name": "Test QR analytic", "type": "bank", "code": "QRA"}
        )
        cls.rule = cls.env["account.reconcile.model"].create(
            {
                "name": "QR gifts",
                "rule_type": "writeoff_suggestion",
                "auto_reconcile": True,
                "match_partner": True,
                "company_id": cls.company.id,
                "qr_type_ids": [
                    Command.set(
                        [cls.env.ref("account_reconcile_compassion_ce.qr_type_1").id]
                    )
                ],
            }
        )

    def _reconcile(self):
        """Book a payment with a QR reference of type 1 whose product is the
        test product (the product of a gift comes from its sponsorship)."""
        reference = mod10r(f"{self.partner.ref:0>16}0150610000")
        line = self.env["account.bank.statement.line"].create(
            {
                "journal_id": self.journal.id,
                "date": fields.Date.today(),
                "payment_ref": reference,
                "amount": 50.0,
                "partner_id": self.partner.id,
            }
        )
        with patch.object(type(line), "_get_qr_product", lambda st_line: self.product):
            line._do_auto_reconcile(self.rule)
        self.assertTrue(line.is_reconciled)
        return line.move_id.line_ids.filtered(
            lambda ml: ml.account_id.account_type == "income"
        )

    def test_button_distribution_replaced_by_models(self):
        button = self.env["account.reconcile.model"].create(
            {
                "name": "QR gift button",
                "rule_type": "writeoff_button",
                "company_id": self.company.id,
                "line_ids": [
                    Command.create(
                        {
                            "account_id": self.button_account.id,
                            "product_id": self.product.id,
                            "analytic_distribution": {str(self.old_analytic.id): 100},
                        }
                    )
                ],
            }
        )
        booked = self._reconcile()
        # The account and the model of the button, the analytic of the models
        self.assertEqual(booked.account_id, self.button_account)
        self.assertEqual(booked.reconcile_model_id, button)
        self.assertEqual(booked.analytic_distribution, {str(self.analytic.id): 100})

    def test_without_button_distribution_of_models(self):
        booked = self._reconcile()
        self.assertEqual(booked.account_id, self.income_account)
        self.assertEqual(booked.reconcile_model_id, self.rule)
        self.assertEqual(booked.analytic_distribution, {str(self.analytic.id): 100})
