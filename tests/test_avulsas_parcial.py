import unittest
from mrp_avulsas_validacao import etapa_item_avulso


class TestEtapaItemAvulso(unittest.TestCase):
    def test_mostra_situacao_item_sem_sobrescrever_pendentes(self):
        pedido = {"estado": "PENDENTE"}
        self.assertEqual(etapa_item_avulso(pedido, {"status": "ABERTA"}), "Pendente")
        self.assertEqual(etapa_item_avulso(pedido, {"status": "ATENDIDA"}), "Separado")
        self.assertEqual(etapa_item_avulso(pedido, {"status": "ATENDIDA", "entregue_em": "2026-12-11"}), "Entregue")
        self.assertEqual(etapa_item_avulso(pedido, {"status": "RECUSADA"}), "Recusado")

    def test_preserva_entrega_legada_sem_timestamp_no_item(self):
        pedido = {"estado": "ENTREGUE"}
        self.assertEqual(etapa_item_avulso(pedido, {"status": "ATENDIDA"}), "Entregue")
        self.assertEqual(etapa_item_avulso(pedido, {"status": "ABERTA"}), "Pendente")
