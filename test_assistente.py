"""Testes do assistente.

Sem dependências: corre na biblioteca padrão.

    python -m unittest test_assistente -v

Cobre as três coisas que se partem em silêncio: as regras de triagem (a camada
que decide o que nunca custa dinheiro), o tratamento de texto nas duas fronteiras
não confiáveis, e o registo local — incluindo a chave em que assenta.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sqlite3
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from aprender import (
    LIMIAR_DIVERGENCIA,
    compor_pergunta,
    LIMIAR_REESCRITA,
    REGUA,
    agrupar,
    classificar,
    formatar_mensagem,
    juntar_extra,
    mesmo_padrao,
    recolher,
    texto_acrescentado,
)

# O que o modelo devolve ao --perguntar: os campos, não a mensagem montada.
RESPOSTA_PERGUNTA = {
    "abertura": "ok",
    "casos": [{"titulo": "t", "cliente": "c", "assistente": "a",
               "enviaste": "e", "pergunta": "p"}],
    "fecho": "f",
}
from aquecer import (
    CHAVE_ULTIMO_AQUECIMENTO,
    MINUTOS_ATE_AQUECER,
    deve_aquecer,
    minutos_desde_ultima_chamada,
)
from exportar import anonimizar, anonimizar_endereco, palpitar
from medir_deriva import comparar_gravado, fechar_ciclo
from compromissos import fechar, pendentes, procurar
from verificar_kb import analisar_base
import metricas

import eval as eval_mod
from assistente import (
    CATEGORIAS,
    CID_ASSINATURA,
    carregar_assinatura,
    construir_prompt,
    DOMINIOS_BASE,
    FALHAS_SEGUIDAS_PARA_ALERTA,
    PASSAGENS_ENTRE_AVISOS,
    deve_alertar,
    falhas_seguidas,
    Config,
    Correspondencia,
    Graph,
    _com_retentativa,
    agora,
    compromissos_do_fio,
    decidir,
    dias_desde,
    emails_anteriores,
    emails_iguais,
    gravar_compromisso,
    assunto_normalizado,
    buscar_fios_irmaos,
    cliente_nao_consegue_rastrear,
    sinal_expedida_hoje,
    sinais_da_encomenda,
    PAGINAS_FIO_IRMAO,
    combinar_historico,
    conversas_irmas,
    fio_do_mesmo_caso,
    linha_repeticao,
    nota_anexo_em_falta,
    nota_anexos_ignorados,
    sinal_alteracao_entrega,
    SINAL_SEM_RASTREIO,
    resolver_encomenda,
    resumir_compromissos,
    DIAS_COMPROMISSO_SEM_CONFIRMACAO,
    abrir_db,
    carregar_blocklist,
    cortar_citacao,
    cursor_atual,
    cursor_seguro,
    custo_estimado,
    desembrulhar_formulario_contacto,
    desembrulhar_formulario_devolucao,
    desembrulhar_formularios,
    eh_formulario_contacto,
    ESQUEMA_NUCLEO,
    ETIQUETAS,
    ETIQUETA_SEGUIMENTO,
    ETIQUETA_URGENTE,
    ACAO_HUMANA_NOTA_INTERNA,
    MOTIVO_NOTA_INTERNA,
    NOTA_INTERNA_CABECALHO,
    NOTA_INTERNA_RODAPE,
    montar_nota_interna,
    nota_interna_html,
    remover_nota_interna,
    etiquetas,
    seguimento_do_fio,
    sem_fuga_de_esquema,
    extrair_numero_encomenda,
    extrair_numeros_encomenda,
    gravar_meta,
    ja_processado,
    ler_meta,
    para_html,
    partir_mensagem,
    para_texto,
    processar,
    registar,
    resumir_encomenda,
    resumir_historico,
    saudacao,
    selecionar_anexos_de_imagem,
    verificar_restricao_diaria,
    sem_lixo_apos_assinatura,
    triar,
    triar_cabecalhos,
)

CAIXA = "apoio@loja.pt"


def cfg(**over: object) -> Config:
    base: dict[str, object] = {
        "api_key": "x", "tenant_id": "x", "client_id": "x", "client_secret": "x",
        "shopify_store": "x.myshopify.com", "shopify_client_id": "x",
        "shopify_client_secret": "x",
        "mailbox": CAIXA, "modelo": "claude-sonnet-5",
        "knowledge_dir": Path("knowledge"), "blocklist": Path("blocklist.txt"),
        "db": Path("t.db"), "max_body": 4000, "dry_run": True,
        "fio_mensagens": 8, "fio_chars": 400, "resolver_identidade": True,
        "pre_rascunhos": True, "notas_internas": False, "registo_compromissos": True,
        "respostas_parciais": True, "processar_imagens": True,
        "empresa": "A Loja", "assinatura": "Equipa",
        "assinatura_imagem": None,
        "cat_rascunho": "IA-Rascunhado", "cat_humano": "Precisa de humano",
        "aviso": "--- rascunho automático ---",
        "outra_caixa_verificacao": "",
    }
    base.update(over)
    return Config(**base)  # type: ignore[arg-type]


def msg(**over: object) -> dict:
    base: dict[str, object] = {
        "id": "AAMk-1",
        "message_id": "<abc@mail.gmail.com>",
        "conversation_id": "conv-1",
        "assunto": "Dúvida sobre uma encomenda",
        "de": "cliente@gmail.com",
        "nome": "Ana Silva",
        "para": [CAIXA],
        "cc": [],
        "recebido": "2026-08-06T10:00:00Z",
        "categorias": [],
        "cabecalhos": [],
        "corpo": "Boa tarde, quando chega a minha encomenda?",
    }
    base.update(over)
    return base


BLOQUEADOS = frozenset(DOMINIOS_BASE)


class Triagem(unittest.TestCase):
    def test_email_de_cliente_passa(self) -> None:
        self.assertIsNone(triar(msg(), cfg(), BLOQUEADOS))

    def test_ja_processado(self) -> None:
        self.assertEqual(
            triar(msg(categorias=["IA-Rascunhado"]), cfg(), BLOQUEADOS), "ja-processado"
        )
        self.assertEqual(
            triar(msg(categorias=["Precisa de humano"]), cfg(), BLOQUEADOS),
            "ja-processado",
        )

    def test_outras_categorias_nao_bloqueiam(self) -> None:
        self.assertIsNone(triar(msg(categorias=["Urgente"]), cfg(), BLOQUEADOS))

    def test_anti_ciclo_dominio_proprio(self) -> None:
        """Um email do nosso domínio é um colega ou o nosso próprio rascunho."""
        self.assertEqual(
            triar(msg(de="joao@loja.pt"), cfg(), BLOQUEADOS), "dominio-proprio"
        )

    def test_a_propria_caixa(self) -> None:
        self.assertEqual(triar(msg(de=CAIXA), cfg(), BLOQUEADOS), "a-propria-caixa")

    def test_remetentes_automaticos(self) -> None:
        for endereco in (
            "noreply@parceiro.com", "no-reply@parceiro.com", "NoReply@Parceiro.com",
            "notifications@app.io", "mailer-daemon@servidor.net",
            "bounces+1@campanha.co", "newsletter@revista.pt",
        ):
            with self.subTest(endereco=endereco):
                motivo = triar(msg(de=endereco.lower()), cfg(), BLOQUEADOS)
                self.assertIsNotNone(motivo)
                self.assertTrue(motivo.startswith("remetente-automatico"))

    def test_dominio_bloqueado(self) -> None:
        motivo = triar(msg(de="pedidos@shopify.com"), cfg(), BLOQUEADOS)
        self.assertTrue(motivo.startswith("dominio-bloqueado"))

    def test_subdominio_bloqueado(self) -> None:
        motivo = triar(msg(de="alertas@mail.stripe.com"), cfg(), BLOQUEADOS)
        self.assertTrue(motivo.startswith("dominio-bloqueado"))

    def test_dominio_parecido_nao_bloqueia(self) -> None:
        """notshopify.com não pode casar com shopify.com."""
        self.assertIsNone(triar(msg(de="ana@notshopify.com"), cfg(), BLOQUEADOS))

    def test_formulario_contacto_shopify_passa(self) -> None:
        """mailer@shopify.com com o assunto do formulário não é bloqueado —

        é um cliente real disfarçado de notificação (visto em produção,
        18/08/2026): o replyTo já aponta para o cliente, só falta não
        descartar a mensagem antes de a poder desembrulhar.
        """
        motivo = triar(
            msg(de="mailer@shopify.com",
                assunto="Nova mensagem de cliente em 17/08/2026 às 14:45"),
            cfg(), BLOQUEADOS,
        )
        self.assertIsNone(motivo)

    def test_formulario_contacto_shopify_em_ingles_passa(self) -> None:
        """4 casos reais entre 29/08 e 01/09/2026 ficaram bloqueados como
        dominio-bloqueado:shopify.com por o assunto vir em inglês -- o
        padrão só reconhecia "Nova mensagem de cliente". Este teste é
        literalmente um dos assuntos reais encontrados na base de produção."""
        motivo = triar(
            msg(de="mailer@shopify.com",
                assunto="New customer message on August 29, 2026 at 1:35 pm"),
            cfg(), BLOQUEADOS,
        )
        self.assertIsNone(motivo)

    def test_mailer_shopify_com_outro_assunto_continua_bloqueado(self) -> None:
        """A exceção é só para o formulário de contacto, não para mailer@ em geral."""
        motivo = triar(
            msg(de="mailer@shopify.com", assunto="A tua fatura mensal"),
            cfg(), BLOQUEADOS,
        )
        self.assertTrue(motivo.startswith("dominio-bloqueado"))

    def test_outro_local_shopify_com_assunto_de_formulario_continua_bloqueado(self) -> None:
        """Só mailer@shopify.com tem a exceção, não qualquer remetente do domínio."""
        motivo = triar(
            msg(de="pedidos@shopify.com",
                assunto="Nova mensagem de cliente em 17/08/2026 às 14:45"),
            cfg(), BLOQUEADOS,
        )
        self.assertTrue(motivo.startswith("dominio-bloqueado"))

    def test_formulario_devolucao_formspree_passa(self) -> None:
        """noreply@formspree.io com o assunto do formulário de devolução não é
        bloqueado como remetente automático -- é uma submissão real do
        formulário de devolução do site, disfarçada de notificação (visto em
        produção, 22/08/2026: todas as submissões estavam a ser descartadas
        desde sempre, "noreply" apanhava-as em _ROBOS)."""
        motivo = triar(
            msg(de="noreply@formspree.io", assunto="New submission from Devolução site"),
            cfg(), BLOQUEADOS,
        )
        self.assertIsNone(motivo)

    def test_formspree_com_outro_assunto_continua_bloqueado(self) -> None:
        """A exceção é só para o formulário de devolução, não para o Formspree em geral."""
        motivo = triar(
            msg(de="noreply@formspree.io", assunto="The Missing Step in Your AI-Generated Form"),
            cfg(), BLOQUEADOS,
        )
        self.assertTrue(motivo.startswith("remetente-automatico"))

    def test_outro_local_formspree_com_assunto_de_formulario_continua_bloqueado(self) -> None:
        """Só noreply@formspree.io tem a exceção, não qualquer remetente do domínio."""
        motivo = triar(
            msg(de="newsletter@formspree.io", assunto="New submission from Devolução site"),
            cfg(), BLOQUEADOS,
        )
        self.assertTrue(motivo.startswith("remetente-automatico"))

    def test_loja_nao_e_destinataria(self) -> None:
        self.assertEqual(
            triar(msg(para=["outra@empresa.pt"], cc=[]), cfg(), BLOQUEADOS),
            "nao-endereçado",
        )

    def test_loja_em_cc_passa(self) -> None:
        self.assertIsNone(
            triar(msg(para=["outra@empresa.pt"], cc=[CAIXA]), cfg(), BLOQUEADOS)
        )

    def test_sem_destinatarios_passa(self) -> None:
        """Entrega por Bcc não tem destinatários: decide o modelo, não a triagem."""
        self.assertIsNone(triar(msg(para=[], cc=[]), cfg(), BLOQUEADOS))

    def test_sem_remetente(self) -> None:
        self.assertEqual(triar(msg(de=""), cfg(), BLOQUEADOS), "sem-remetente")


class TriagemCabecalhos(unittest.TestCase):
    def test_mensagem_normal_passa(self) -> None:
        self.assertIsNone(triar_cabecalhos(msg(cabecalhos=[("Received", "mx.gmail.com")])))

    def test_list_unsubscribe(self) -> None:
        motivo = triar_cabecalhos(msg(cabecalhos=[("List-Unsubscribe", "<https://x>")]))
        self.assertTrue(motivo.startswith("cabecalho-massa"))

    def test_feedback_id_bloqueia_fora_do_formulario_de_contacto(self) -> None:
        """feedback-id continua a ser sinal de bulk mail para o resto do correio."""
        motivo = triar_cabecalhos(msg(cabecalhos=[("Feedback-ID", "1:2:3:SendGrid")]))
        self.assertEqual(motivo, "cabecalho-massa:feedback-id")

    def test_feedback_id_nao_bloqueia_formulario_de_contacto(self) -> None:
        """A Shopify carimba feedback-id em tudo o que reencaminha, incluindo o
        formulário de contacto -- não é bulk mail aqui (visto em produção,
        20/08/2026: um cliente real ficava descartado em silêncio).

        veio_do_formulario_contacto=True simula o que processar() calcula
        antes de desembrulhar_formulario_contacto() substituir msg["de"] --
        a esta altura, no fluxo real, msg["de"] já não é
        "mailer@shopify.com"."""
        motivo = triar_cabecalhos(
            msg(cabecalhos=[("Feedback-ID", "1:2:3:SendGrid")]),
            veio_do_formulario_contacto=True,
        )
        self.assertIsNone(motivo)

    def test_outro_cabecalho_massa_continua_a_bloquear_formulario_de_contacto(self) -> None:
        """A exceção é só para feedback-id -- outros sinais de bulk mail continuam
        a bloquear o formulário de contacto na mesma."""
        motivo = triar_cabecalhos(
            msg(cabecalhos=[("List-Unsubscribe", "<https://x>")]),
            veio_do_formulario_contacto=True,
        )
        self.assertEqual(motivo, "cabecalho-massa:list-unsubscribe")

    def test_list_unsubscribe_bloqueia_fora_do_formulario_de_devolucao(self) -> None:
        """list-unsubscribe continua a ser sinal de bulk mail para o resto do correio."""
        motivo = triar_cabecalhos(msg(cabecalhos=[("List-Unsubscribe", "<https://x>")]))
        self.assertEqual(motivo, "cabecalho-massa:list-unsubscribe")

    def test_list_unsubscribe_nao_bloqueia_formulario_de_devolucao(self) -> None:
        """O Formspree carimba list-unsubscribe em tudo o que envia, incluindo
        as submissões do formulário de devolução do site -- não é bulk mail
        aqui (visto em produção, 22/08/2026: todas as submissões deste
        formulário estavam a ser descartadas desde sempre)."""
        motivo = triar_cabecalhos(
            msg(cabecalhos=[("List-Unsubscribe", "<https://x>")]),
            veio_do_formulario_devolucao=True,
        )
        self.assertIsNone(motivo)

    def test_outro_cabecalho_massa_continua_a_bloquear_formulario_de_devolucao(self) -> None:
        """A exceção é só para list-unsubscribe -- outros sinais de bulk mail
        continuam a bloquear o formulário de devolução na mesma."""
        motivo = triar_cabecalhos(
            msg(cabecalhos=[("Feedback-ID", "1:2:3:SendGrid")]),
            veio_do_formulario_devolucao=True,
        )
        self.assertEqual(motivo, "cabecalho-massa:feedback-id")

    def test_cabecalho_e_insensivel_a_maiusculas(self) -> None:
        self.assertIsNotNone(triar_cabecalhos(msg(cabecalhos=[("list-ID", "<news>")])))

    def test_precedence_massa(self) -> None:
        for valor in ("bulk", "list", "junk", "auto_reply", "Bulk"):
            with self.subTest(valor=valor):
                self.assertEqual(
                    triar_cabecalhos(msg(cabecalhos=[("Precedence", valor)])),
                    "precedence-massa",
                )

    def test_precedence_normal_passa(self) -> None:
        self.assertIsNone(triar_cabecalhos(msg(cabecalhos=[("Precedence", "normal")])))

    def test_auto_submitted(self) -> None:
        for valor in ("auto-generated", "auto-replied", "AUTO-NOTIFIED"):
            with self.subTest(valor=valor):
                self.assertEqual(
                    triar_cabecalhos(msg(cabecalhos=[("Auto-Submitted", valor)])),
                    "auto-submitted",
                )

    def test_auto_submitted_no_passa(self) -> None:
        """RFC 3834: `no` é o que uma mensagem escrita por uma pessoa diz."""
        self.assertIsNone(triar_cabecalhos(msg(cabecalhos=[("Auto-Submitted", "no")])))

    def test_corpo_vazio(self) -> None:
        self.assertEqual(triar_cabecalhos(msg(corpo="  \n ")), "corpo-vazio")


class FormularioContactoShopify(unittest.TestCase):
    """Mensagens de cliente reencaminhadas pelo Shopify como mailer@shopify.com.

    O corpo real (visto ao vivo em produção, 18/08/2026, via Graph) é o texto
    já achatado pelo para_texto()/cortar_citacao() do detalhe do email — daí
    o formato "Rótulo:\\n\\nValor" usado nos casos abaixo, não HTML.
    """

    CORPO_REAL = (
        "Recebeu uma nova mensagem do formulário de contacto da sua loja "
        "online.\n\nCódigo do país:\n\nPT\n\nName:\n\nPatrícia Exemplo\n\n"
        "E-mail:\n\npatricia.exemplo@cliente.example\n\nPhone:\n\n900000001"
        "\n\nCorpo:\n\nBoa tarde, já tinha enviado email mas não recebi "
        "mais resposta.\n\nWebsite:\n\n"
    )

    def test_extrai_remetente_real_e_corpo(self) -> None:
        m = msg(de="mailer@shopify.com", nome="tripat3s (Shopify)",
                corpo=self.CORPO_REAL)
        self.assertTrue(desembrulhar_formulario_contacto(m))
        self.assertEqual(m["de"], "patricia.exemplo@cliente.example")
        self.assertEqual(m["nome"], "Patrícia Exemplo")
        self.assertIn("já tinha enviado email", m["corpo"])
        # O campo "Website" do formulário (sempre vazio nos casos reais) não
        # deve ficar pendurado no fim do texto que vai para o modelo.
        self.assertNotIn("Website", m["corpo"])

    def test_corpo_sem_marcador_do_formulario_nao_mexe_na_mensagem(self) -> None:
        """Uma notificação genuína do Shopify não deve ser confundida com isto."""
        original = msg(de="mailer@shopify.com", corpo="Aviso qualquer da plataforma.")
        m = dict(original)
        self.assertFalse(desembrulhar_formulario_contacto(m))
        self.assertEqual(m, original)

    def test_corpo_sem_email_valido_nao_mexe_na_mensagem(self) -> None:
        original = msg(
            de="mailer@shopify.com",
            corpo="Recebeu uma nova mensagem do formulário de contacto da "
                  "sua loja online.\n\nName:\n\nAlguém\n\nCorpo:\n\nOlá.",
        )
        m = dict(original)
        self.assertFalse(desembrulhar_formulario_contacto(m))
        self.assertEqual(m, original)

    CORPO_REAL_INGLES = (
        "You received a new message from your online store's contact form."
        "\n\nCountry Code:\n\nPT\n\nName:\n\nGonçalo Exemplo\n\nEmail:\n\n"
        "goncalo.exemplo@cliente.example\n\nPhone:\n\n900000003\n\nBody:\n\neu "
        "comprei os inpods pro 2.0 e eles estão constantemente a parar a "
        "música do nada\n\nWebsite:\n\n"
    )

    def test_versao_inglesa_do_formulario_tambem_se_reconhece(self) -> None:
        """Corpo real de 09/09/2026, o primeiro caso inglês visto de facto.

        A 02/09 o assunto inglês passou a ser reconhecido, mas o rótulo do
        corpo foi adivinhado como "Message:" -- é "Body:". Entre 02 e
        09/09/2026 cada submissão em inglês passava a triagem e morria em
        silêncio como "formulario-contacto-nao-reconhecido".
        """
        m = msg(de="mailer@shopify.com", nome="tripat3s (Shopify)",
                assunto="New customer message on tripat3s",
                corpo=self.CORPO_REAL_INGLES)
        self.assertTrue(eh_formulario_contacto(m))
        self.assertTrue(desembrulhar_formulario_contacto(m))
        self.assertEqual(m["de"], "goncalo.exemplo@cliente.example")
        self.assertEqual(m["nome"], "Gonçalo Exemplo")
        self.assertIn("inpods pro 2.0", m["corpo"])
        self.assertNotIn("Website", m["corpo"])
        self.assertNotIn("Country Code", m["corpo"])

    def test_variante_inglesa_com_message_continua_aceite(self) -> None:
        m = msg(
            de="mailer@shopify.com", nome="tripat3s (Shopify)",
            corpo="You received a new message from your online store's "
                  "contact form.\n\nName:\n\nJohn Doe\n\nEmail:\n\n"
                  "john@example.com\n\nMessage:\n\nHi, still waiting on my "
                  "order.\n\nWebsite:\n\n",
        )
        self.assertTrue(desembrulhar_formulario_contacto(m))
        self.assertEqual(m["de"], "john@example.com")
        self.assertIn("still waiting", m["corpo"])


class FormularioDevolucaoFormspree(unittest.TestCase):
    """Submissões do formulário de devolução do site, reencaminhadas pelo
    Formspree como noreply@formspree.io.

    O corpo real (visto ao vivo em produção, 22/08/2026, via Graph) é uma
    lista plana de "campo\\n\\nvalor\\n\\n" por cada campo do formulário --
    já achatada pelo para_texto() do detalhe do email.
    """

    CORPO_REAL = (
        "You've received a new form submission. --\n\n"
        "New form submission on Devolução site\n\n"
        "Someone just submitted a form on www.tripat3s.com/. "
        "Here's what they had to say:\n\n"
        "numero_pedido\n#71990\n\n"
        "email\nalexandra.exemplo@cliente.example\n\n"
        "nome\nAlexandra Exemplo\n\n"
        "telefone\n900000002\n\n"
        "produto\nFone P9 + capa fone\n\n"
        "motivo_principal\nnao_gostei\n\n"
        "onde_erro\nproduto\n\n"
        "descricao\nO som dos fones ouve-se muito no exterior, os fones não "
        "abafam o som e de um lado ouve-se mais do que no outro.\n\n"
        "detalhe_motivo\nA ligação por Bluetooth faz conflito com outros "
        "dispositivos. Não corresponde à realidade descrita no anúncio.\n\n"
        "foto_1\nimage (1).jpg\n\n"
        "foto_2\nimage (2).jpg\n\n"
    )

    def test_extrai_remetente_real_e_campos(self) -> None:
        m = msg(de="noreply@formspree.io", nome="Formspree", corpo=self.CORPO_REAL)
        self.assertTrue(desembrulhar_formulario_devolucao(m))
        self.assertEqual(m["de"], "alexandra.exemplo@cliente.example")
        self.assertEqual(m["nome"], "Alexandra Exemplo")
        self.assertIn("#71990", m["corpo"])
        self.assertIn("900000002", m["corpo"])
        self.assertIn("não abafam o som", m["corpo"])
        # Os nomes de ficheiro das fotos não interessam ao modelo -- as fotos
        # em si chegam como anexos, apanhados por processar_imagens().
        self.assertNotIn("image (1).jpg", m["corpo"])

    def test_corpo_sem_email_valido_nao_mexe_na_mensagem(self) -> None:
        original = msg(
            de="noreply@formspree.io",
            corpo="New form submission on Devolução site\n\nnome\nAlguém\n\n",
        )
        m = dict(original)
        self.assertFalse(desembrulhar_formulario_devolucao(m))
        self.assertEqual(m, original)


class DesembrulharFormularios(unittest.TestCase):
    """A função partilhada por processar() e pelas ferramentas offline
    (medir_deriva.py, reprocessar.py, eval.py) -- ver Finding L-2: sem ela,
    essas ferramentas descartavam submissões de formulário que a produção
    processa corretamente, porque nunca calculavam os flags que
    triar_cabecalhos() precisa para as exceções de feedback-id/list-unsubscribe.
    """

    def test_email_normal_nao_e_tocado(self) -> None:
        original = msg()
        m = dict(original)
        contacto, devolucao, motivo = desembrulhar_formularios(m)
        self.assertEqual((contacto, devolucao, motivo), (False, False, None))
        self.assertEqual(m, original)

    def test_formulario_de_contacto_reconhecido(self) -> None:
        m = msg(de="mailer@shopify.com", corpo=FormularioContactoShopify.CORPO_REAL)
        contacto, devolucao, motivo = desembrulhar_formularios(m)
        self.assertEqual((contacto, devolucao, motivo), (True, False, None))
        self.assertEqual(m["de"], "patricia.exemplo@cliente.example")

    def test_formulario_de_devolucao_reconhecido(self) -> None:
        # eh_formulario_devolucao() exige também que o assunto bata com o
        # padrão do Formspree -- ao contrário do de contacto, que só olha
        # para o remetente.
        m = msg(
            de="noreply@formspree.io",
            assunto="New submission from Devolução site",
            corpo=FormularioDevolucaoFormspree.CORPO_REAL,
        )
        contacto, devolucao, motivo = desembrulhar_formularios(m)
        self.assertEqual((contacto, devolucao, motivo), (False, True, None))
        self.assertEqual(m["de"], "alexandra.exemplo@cliente.example")

    def test_contacto_com_cara_de_formulario_mas_corpo_nao_bate_certo(self) -> None:
        """Remetente mailer@shopify.com sem o corpo do formulário: descarta,
        e os dois flags voltam a False -- a mensagem nunca chega a
        triar_cabecalhos(), por isso não faz sentido dizer que "veio" de lá."""
        m = msg(de="mailer@shopify.com", corpo="Aviso qualquer da plataforma.")
        self.assertEqual(
            desembrulhar_formularios(m),
            (False, False, "formulario-contacto-nao-reconhecido"),
        )

    def test_devolucao_com_cara_de_formulario_mas_corpo_nao_bate_certo(self) -> None:
        m = msg(
            de="noreply@formspree.io",
            assunto="New submission from Devolução site",
            corpo="New form submission on Devolução site\n\nnome\nAlguém\n\n",
        )
        self.assertEqual(
            desembrulhar_formularios(m),
            (False, False, "formulario-devolucao-nao-reconhecido"),
        )


class _RespostaFalsa:
    def __init__(self, status: int, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.headers = headers or {}


class RetentativaHttp(unittest.TestCase):
    """Graph._pedir() (só GET) e Shopify._procurar() partilham isto -- ver
    Finding M-2. Um 429/5xx é transitório e vale a pena repetir; um 4xx
    permanente (token inválido, pedido mal formado) sai já na primeira, sem
    disfarçar o erro real atrás de tentativas inúteis.
    """

    def setUp(self) -> None:
        # As esperas reais (1s, 2s, ...) tornariam esta classe a mais lenta da
        # suite de longe; o que se testa é a lógica de decisão, não o relógio.
        self._sleep = patch("assistente.time.sleep").start()
        self.addCleanup(patch.stopall)

    def test_sucede_depois_de_um_503(self) -> None:
        respostas = iter([_RespostaFalsa(503), _RespostaFalsa(200)])
        r = _com_retentativa(lambda: next(respostas))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._sleep.call_count, 1)

    def test_esgota_as_tentativas_e_devolve_o_ultimo_erro(self) -> None:
        chamadas = []

        def pedido() -> _RespostaFalsa:
            chamadas.append(1)
            return _RespostaFalsa(429)

        r = _com_retentativa(pedido, tentativas=3)
        self.assertEqual(r.status_code, 429)
        self.assertEqual(len(chamadas), 3)

    def test_erro_permanente_nao_repete(self) -> None:
        chamadas = []

        def pedido() -> _RespostaFalsa:
            chamadas.append(1)
            return _RespostaFalsa(404)

        r = _com_retentativa(pedido, tentativas=3)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(len(chamadas), 1)
        self._sleep.assert_not_called()

    def test_respeita_retry_after_do_429(self) -> None:
        respostas = iter([_RespostaFalsa(429, {"retry-after": "7"}), _RespostaFalsa(200)])
        r = _com_retentativa(lambda: next(respostas))
        self.assertEqual(r.status_code, 200)
        self._sleep.assert_called_once_with(7.0)


class Blocklist(unittest.TestCase):
    def test_ficheiro_em_falta_devolve_a_base(self) -> None:
        self.assertIn("shopify.com", carregar_blocklist(Path("nao-existe.txt")))

    def test_ficheiro_acrescenta_a_base(self) -> None:
        with TemporaryDirectory() as d:
            p = Path(d) / "b.txt"
            p.write_text("# nota\n@Fornecedor.PT\n\nplataforma.com  # inline\n", encoding="utf-8")
            dominios = carregar_blocklist(p)
        self.assertIn("fornecedor.pt", dominios)
        self.assertIn("plataforma.com", dominios)
        self.assertIn("stripe.com", dominios)


class Texto(unittest.TestCase):
    def test_extrai_paragrafos(self) -> None:
        t = para_texto("<p>Boa tarde</p><p>Quando chega?</p>")
        self.assertIn("Boa tarde", t)
        self.assertIn("Quando chega?", t)

    def test_ignora_script_e_style(self) -> None:
        self.assertEqual(para_texto("<style>p{}</style><p>Olá</p><script>x()</script>"), "Olá")

    def test_descodifica_entidades(self) -> None:
        self.assertEqual(para_texto("<p>caf&eacute;&nbsp;preto</p>"), "café preto")

    def test_texto_simples_passa(self) -> None:
        self.assertEqual(para_texto("Sem etiquetas"), "Sem etiquetas")

    def test_corta_separador_do_outlook(self) -> None:
        corpo = "A minha pergunta.\n\nDe: Loja <apoio@loja.pt>\nEnviada: 5 agosto\n\nAntigo"
        self.assertEqual(cortar_citacao(corpo), "A minha pergunta.")

    def test_corta_mensagem_original(self) -> None:
        self.assertEqual(
            cortar_citacao("Obrigada!\n\n-----Mensagem original-----\nAntigo"), "Obrigada!"
        )

    def test_corta_linha_escreveu(self) -> None:
        corpo = "Ainda não chegou.\n\nEm 5 de agosto, Loja escreveu:\n> antigo"
        self.assertEqual(cortar_citacao(corpo), "Ainda não chegou.")

    def test_corta_citacao_do_gmail(self) -> None:
        """O nome vem primeiro, não "Em"/"On" -- é assim que o Gmail cita.

        Achado num email real de cliente: sem esta regra, a resposta anterior da
        própria loja ficava colada à reclamação nova, e ia parar ao modelo.
        """
        corpo = (
            "Ainda não recebi nada, já passou o prazo.\n\n"
            "Atenciosamente,\nCristina Dias\n\n"
            "tripat3s tripat3s <info@tripat3s.com> escreveu em seg., "
            "10/08/2026 às 19:30 :\n\n"
            "Boa tarde Cristina,\n\nSim, o prazo indicado já foi ultrapassado."
        )
        cortado = cortar_citacao(corpo)
        self.assertIn("Ainda não recebi nada", cortado)
        self.assertNotIn("Boa tarde Cristina", cortado)

    def test_corta_citacao_em_preview_achatado(self) -> None:
        """O bodyPreview do Graph vem numa linha só e sem o <email>.

        Sem isto, uma resposta de quatro palavras trazia colada a mensagem
        inteira que estava a citar, e gastava o orçamento do fio a repetir o
        que já está noutras linhas do histórico.
        """
        preview = (
            "Por mim tudo bem tripat3s tripat3s escreveu em qui., "
            "6/08/2026 às 03:30 : Boa noite, Lamentamos que o problema se mantenha."
        )
        cortado = cortar_citacao(preview)
        self.assertIn("Por mim tudo bem", cortado)
        self.assertNotIn("Lamentamos", cortado)

    def test_nao_corta_escreveu_em_texto_normal(self) -> None:
        # "escreveu em" só marca citação quando vem seguido de data
        texto = "O meu filho escreveu em papel que gostou muito dos fones."
        self.assertEqual(cortar_citacao(texto), texto)

    def test_corta_citacao_achatada_em_ingles(self) -> None:
        cortado = cortar_citacao("Hi, John Smith wrote on Thu, 6/08/2026 at 10:00 : Hello")
        self.assertIn("Hi,", cortado)
        self.assertNotIn("Hello", cortado)

    def test_corta_linhas_citadas_no_fim(self) -> None:
        self.assertEqual(cortar_citacao("Nova\n> antiga\n> antiga"), "Nova")

    def test_nunca_devolve_vazio(self) -> None:
        self.assertTrue(cortar_citacao("-----Mensagem original-----\nSó citação"))


class HtmlDeSaida(unittest.TestCase):
    """O corpo vem do modelo, que leu um email não confiável. É escapado, não filtrado."""

    def test_envolve_paragrafos(self) -> None:
        self.assertEqual(para_html("Olá\n\nAdeus"), "<p>Olá</p><p>Adeus</p>")

    def test_quebra_de_linha_simples(self) -> None:
        self.assertEqual(para_html("Uma\nDuas"), "<p>Uma<br>Duas</p>")

    def test_escapa_html(self) -> None:
        saida = para_html("<script>alert(1)</script>")
        self.assertNotIn("<script>", saida)
        self.assertIn("&lt;script&gt;", saida)

    def test_escapa_e_comercial(self) -> None:
        self.assertEqual(para_html("Portes & taxas"), "<p>Portes &amp; taxas</p>")

    def test_texto_vazio(self) -> None:
        self.assertEqual(para_html("   "), "")


class AssinaturaEmImagem(unittest.TestCase):
    """A imagem colada no fim de cada rascunho: como é lida e como chega ao
    Graph. O que se protege aqui é o custo -- a imagem entra depois da resposta
    estar escrita, nunca no prompt -- e o facto de uma falha no anexo não poder
    levar o rascunho à frente."""

    def imagem(self, pasta: str, nome: str = "assinatura.png",
               dados: bytes = b"bytes-de-imagem") -> Path:
        caminho = Path(pasta) / nome
        caminho.write_bytes(dados)
        return caminho

    def graph_falso(self, assinatura: dict | None) -> tuple[Graph, list[tuple]]:
        """Um Graph sem rede nem credenciais: só o que criar_rascunho() toca."""
        g = Graph.__new__(Graph)
        g.base = "https://graph.example/v1.0/users/apoio@loja.pt"
        g.assinatura_img = assinatura
        chamadas: list[tuple] = []

        def _pedir(metodo: str, url: str, **kw: object) -> dict:
            chamadas.append((metodo, url, kw.get("json")))
            return {"id": "AAMk-novo"}

        g._pedir = _pedir  # type: ignore[method-assign]
        return g, chamadas

    def test_le_a_imagem_e_monta_o_bloco(self) -> None:
        with TemporaryDirectory() as pasta:
            a = carregar_assinatura(self.imagem(pasta), "A Loja")
        self.assertEqual(a["tipo"], "image/png")
        self.assertEqual(a["bytes"], len(b"bytes-de-imagem"))
        self.assertIn(f'src="cid:{CID_ASSINATURA}"', a["html"])
        self.assertIn('alt="A Loja"', a["html"])

    def test_alt_com_aspas_nao_parte_o_html(self) -> None:
        with TemporaryDirectory() as pasta:
            a = carregar_assinatura(self.imagem(pasta), 'A "Loja"')
        self.assertNotIn('alt="A "Loja""', a["html"])
        self.assertIn("&quot;", a["html"])

    def test_ficheiro_que_nao_existe_falha_no_arranque(self) -> None:
        with TemporaryDirectory() as pasta:
            with self.assertRaises(SystemExit):
                carregar_assinatura(Path(pasta) / "nao-existe.png", "A Loja")

    def test_ficheiro_vazio_falha(self) -> None:
        with TemporaryDirectory() as pasta:
            with self.assertRaises(SystemExit):
                carregar_assinatura(self.imagem(pasta, dados=b""), "A Loja")

    def test_ficheiro_grande_demais_falha(self) -> None:
        with TemporaryDirectory() as pasta:
            grande = self.imagem(pasta, dados=b"x" * (3 * 1024 * 1024 + 1))
            with self.assertRaises(SystemExit):
                carregar_assinatura(grande, "A Loja")

    def test_o_que_nao_e_imagem_falha(self) -> None:
        with TemporaryDirectory() as pasta:
            with self.assertRaises(SystemExit):
                carregar_assinatura(self.imagem(pasta, nome="notas.txt"), "A Loja")

    def test_sem_assinatura_o_rascunho_sai_como_antes(self) -> None:
        g, chamadas = self.graph_falso(None)
        g.criar_rascunho("AAMk-1", "<p>Olá</p>")
        self.assertEqual(len(chamadas), 1)
        self.assertEqual(chamadas[0][2], {"comment": "<p>Olá</p>"})

    def test_com_assinatura_cola_o_bloco_e_pendura_o_anexo(self) -> None:
        with TemporaryDirectory() as pasta:
            a = carregar_assinatura(self.imagem(pasta), "A Loja")
        g, chamadas = self.graph_falso(a)
        self.assertEqual(g.criar_rascunho("AAMk-1", "<p>Olá</p>"), "AAMk-novo")

        self.assertEqual(len(chamadas), 2)
        corpo = chamadas[0][2]["comment"]
        self.assertTrue(corpo.startswith("<p>Olá</p>"), corpo)
        self.assertIn(f"cid:{CID_ASSINATURA}", corpo)

        metodo, url, anexo = chamadas[1]
        self.assertEqual(metodo, "POST")
        self.assertTrue(url.endswith("/messages/AAMk-novo/attachments"), url)
        self.assertTrue(anexo["isInline"])
        self.assertEqual(anexo["contentId"], CID_ASSINATURA)
        self.assertEqual(anexo["contentType"], "image/png")
        self.assertEqual(anexo["@odata.type"], "#microsoft.graph.fileAttachment")

    def test_a_nota_vai_no_mesmo_createreply_depois_da_assinatura(self) -> None:
        """Um único POST, ao createReply da conversa do cliente: a nota é um
        bloco no fim do mesmo rascunho, nunca uma mensagem nova em Rascunhos.
        Depois da imagem da loja, para ser a última coisa antes da citação."""
        with TemporaryDirectory() as pasta:
            a = carregar_assinatura(self.imagem(pasta), "A Loja")
        g, chamadas = self.graph_falso(a)
        g.criar_rascunho("AAMk-1", "<p>Olá</p>", "<hr><div>NOTA</div>")

        posts = [c for c in chamadas if c[0] == "POST"]
        criar = [c for c in posts if c[1].endswith("/createReply")]
        self.assertEqual(len(criar), 1)
        # Nenhum POST a /messages: era assim que a nota se criava à parte.
        self.assertEqual([c for c in posts if c[1].endswith("/messages")], [])
        corpo = criar[0][2]["comment"]
        self.assertLess(corpo.index("<p>Olá</p>"), corpo.index(f"cid:{CID_ASSINATURA}"))
        self.assertLess(corpo.index(f"cid:{CID_ASSINATURA}"), corpo.index("NOTA"))

    def test_rascunho_so_com_nota_nao_leva_assinatura_da_loja(self) -> None:
        """Não é um email para o cliente: não leva o bloco da assinatura nem
        o anexo da imagem (585 KB por rascunho, para nada)."""
        with TemporaryDirectory() as pasta:
            a = carregar_assinatura(self.imagem(pasta), "A Loja")
        g, chamadas = self.graph_falso(a)
        self.assertEqual(g.criar_rascunho("AAMk-1", "", "<hr><div>NOTA</div>"),
                         "AAMk-novo")

        self.assertEqual(len(chamadas), 1)                     # sem /attachments
        self.assertTrue(chamadas[0][1].endswith("/createReply"), chamadas[0][1])
        self.assertEqual(chamadas[0][2], {"comment": "<hr><div>NOTA</div>"})

    def test_falha_no_anexo_nao_deita_o_rascunho_fora(self) -> None:
        with TemporaryDirectory() as pasta:
            a = carregar_assinatura(self.imagem(pasta), "A Loja")
        g, _ = self.graph_falso(a)

        def _pedir(metodo: str, url: str, **kw: object) -> dict:
            if url.endswith("/attachments"):
                raise RuntimeError("Graph 503: servidor ocupado")
            return {"id": "AAMk-novo"}

        g._pedir = _pedir  # type: ignore[method-assign]
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(g.criar_rascunho("AAMk-1", "<p>Olá</p>"), "AAMk-novo")
        self.assertIn("erro-assinatura", saida.getvalue())

    def test_o_anexo_nao_e_tentado_duas_vezes(self) -> None:
        """Um POST repetido penduraria a imagem duas vezes -- 585 KB de cada."""
        with TemporaryDirectory() as pasta:
            a = carregar_assinatura(self.imagem(pasta), "A Loja")
        g, chamadas = self.graph_falso(a)
        tentativas: list[str] = []

        def _pedir(metodo: str, url: str, **kw: object) -> dict:
            if url.endswith("/attachments"):
                tentativas.append(url)
                raise RuntimeError("Graph 503: servidor ocupado")
            return {"id": "AAMk-novo"}

        g._pedir = _pedir  # type: ignore[method-assign]
        with contextlib.redirect_stdout(io.StringIO()):
            g.criar_rascunho("AAMk-1", "<p>Olá</p>")
        self.assertEqual(len(tentativas), 1)


class LixoAposAssinatura(unittest.TestCase):
    """Rede de segurança contra um glitch de geração visto em produção:
    "tripat3sascamentoaao_confirmar" em vez de só "tripat3s"."""

    def test_texto_limpo_fica_igual(self) -> None:
        texto = "Com os melhores cumprimentos,\ntripat3s"
        self.assertEqual(sem_lixo_apos_assinatura(texto, "tripat3s"), texto)

    def test_corta_lixo_colado_sem_espaco(self) -> None:
        texto = "Com os melhores cumprimentos,\ntripat3sascamentoaao_confirmar"
        self.assertEqual(
            sem_lixo_apos_assinatura(texto, "tripat3s"),
            "Com os melhores cumprimentos,\ntripat3s",
        )

    def test_assinatura_ausente_fica_igual(self) -> None:
        texto = "Com os melhores cumprimentos,\nEquipa"
        self.assertEqual(sem_lixo_apos_assinatura(texto, "tripat3s"), texto)

    def test_usa_a_ultima_ocorrencia(self) -> None:
        texto = "tripat3s vende fones.\n\nCom os melhores cumprimentos,\ntripat3slixo"
        self.assertTrue(sem_lixo_apos_assinatura(texto, "tripat3s").endswith("tripat3s"))

    def test_texto_ou_assinatura_vazios(self) -> None:
        self.assertEqual(sem_lixo_apos_assinatura("", "tripat3s"), "")
        self.assertEqual(sem_lixo_apos_assinatura("texto", ""), "texto")


class Saudacao(unittest.TestCase):
    """Regra do lojista, 28/08/2026: "Olá" substitui bom dia/boa tarde/boa
    noite -- confirmado a partir de edições reais em produção."""

    def test_e_sempre_ola(self) -> None:
        self.assertEqual(saudacao(), "Olá")

    def test_nao_depende_da_hora(self) -> None:
        # saudacao() já não aceita argumento nenhum -- não há mais uma hora
        # para variar. Chamar sem argumentos várias vezes dá sempre o mesmo.
        self.assertEqual(saudacao(), saudacao())


class NumeroDeEncomenda(unittest.TestCase):
    def test_no_assunto(self) -> None:
        self.assertEqual(
            extrair_numero_encomenda("Encomenda #71910", "sem número aqui"), "71910"
        )

    def test_no_corpo_com_ordinal(self) -> None:
        self.assertEqual(
            extrair_numero_encomenda("Dúvida", "a minha encomenda n.º 71910 não chegou"),
            "71910",
        )

    def test_palavra_encomenda_sem_hash(self) -> None:
        self.assertEqual(
            extrair_numero_encomenda("Estado", "estado da encomenda 71910, por favor"),
            "71910",
        )

    def test_sem_numero(self) -> None:
        self.assertIsNone(extrair_numero_encomenda("Dúvida", "quero saber sobre o produto"))

    def test_numero_curto_nao_conta(self) -> None:
        # com menos de 4 dígitos é demasiado fácil confundir com outra coisa
        # (código postal, quantidade); mais vale não extrair do que extrair mal
        self.assertIsNone(extrair_numero_encomenda("Dúvida", "tenho 42 anos"))

    def test_dois_numeros_no_assunto(self) -> None:
        """Visto em produção, 22/08/2026: cliente com duas devoluções em curso
        mencionou as duas encomendas no assunto, só a primeira era resolvida."""
        self.assertEqual(
            extrair_numeros_encomenda("Pedido de devolução – Encomendas #71039 e #70852", ""),
            ["71039", "70852"],
        )

    def test_um_numero_so_devolve_lista_de_um(self) -> None:
        self.assertEqual(
            extrair_numeros_encomenda("Encomenda #71910", "sem número aqui"), ["71910"]
        )

    def test_numero_repetido_nao_duplica(self) -> None:
        self.assertEqual(
            extrair_numeros_encomenda("Encomenda #71910", "a encomenda 71910 já chegou?"),
            ["71910"],
        )

    def test_sem_numero_devolve_lista_vazia(self) -> None:
        self.assertEqual(extrair_numeros_encomenda("Dúvida", "sem número nenhum"), [])


class ResumoDeEncomenda(unittest.TestCase):
    def test_inclui_rastreio_quando_existe(self) -> None:
        encomenda = {
            "name": "#71910", "created_at": "2026-08-09T10:00:00Z",
            "financial_status": "paid", "fulfillment_status": "fulfilled",
            "fulfillments": [{"tracking_number": "RR123", "tracking_url": "https://t.pt/RR123"}],
        }
        resumo = resumir_encomenda(encomenda)
        self.assertIn("#71910", resumo)
        self.assertIn("pago", resumo)
        self.assertIn("expedida", resumo)
        self.assertIn("RR123", resumo)

    def test_sem_expedicao_nao_inventa_rastreio(self) -> None:
        encomenda = {
            "name": "#71911", "created_at": "2026-08-10T10:00:00Z",
            "financial_status": "pending", "fulfillment_status": None,
            "fulfillments": [],
        }
        resumo = resumir_encomenda(encomenda)
        self.assertIn("ainda não expedida", resumo)
        self.assertIn("pagamento pendente", resumo)
        self.assertNotIn("rastreio", resumo.lower().split("\n")[-1])

    def test_encomenda_cancelada(self) -> None:
        encomenda = {
            "name": "#71912", "created_at": "2026-08-11T10:00:00Z",
            "cancelled_at": "2026-08-12T10:00:00Z",
            "financial_status": "refunded", "fulfillment_status": None,
            "fulfillments": [],
        }
        resumo = resumir_encomenda(encomenda)
        self.assertIn("Cancelada em", resumo)

    def test_inclui_estado_do_envio_quando_a_shopify_o_devolve(self) -> None:
        """A Shopify já devolve isto no fulfillment; só faltava ler.

        Achado ao auditar o pipeline, 18/08/2026: o código só lia
        tracking_number e tracking_url, e descartava shipment_status e
        tracking_company que já vinham na mesma resposta.
        """
        encomenda = {
            "name": "#71920", "created_at": "2026-08-13T10:00:00Z",
            "financial_status": "paid", "fulfillment_status": "fulfilled",
            "fulfillments": [{
                "tracking_number": "RR456", "tracking_url": "https://t.pt/RR456",
                "tracking_company": "CTT", "shipment_status": "in_transit",
            }],
        }
        resumo = resumir_encomenda(encomenda)
        self.assertIn("CTT", resumo)
        self.assertIn("em trânsito", resumo)

    def test_sem_estado_do_envio_nao_inventa_nada(self) -> None:
        """Nem toda transportadora está reconhecida pela Shopify -- sem o
        campo, o resumo continua só com o que já existia."""
        encomenda = {
            "name": "#71921", "created_at": "2026-08-13T10:00:00Z",
            "financial_status": "paid", "fulfillment_status": "fulfilled",
            "fulfillments": [{"tracking_number": "RR789", "tracking_url": "https://t.pt/RR789"}],
        }
        resumo = resumir_encomenda(encomenda)
        self.assertNotIn("Transportadora", resumo)
        self.assertNotIn("Estado do envio", resumo)


class AnexosDeImagem(unittest.TestCase):
    def _anexo(self, **over: object) -> dict:
        base = {
            "@odata.type": "#microsoft.graph.fileAttachment",
            "id": "AAMk-anexo-1", "name": "foto.jpg", "contentType": "image/jpeg",
            "size": 500_000, "isInline": False,
        }
        base.update(over)
        return base

    def test_imagem_valida_e_selecionada(self) -> None:
        imagens, ignorados = selecionar_anexos_de_imagem([self._anexo()])
        self.assertEqual(len(imagens), 1)
        self.assertEqual(ignorados, [])

    def test_imagem_inline_e_ignorada_em_silencio(self) -> None:
        """O logótipo da assinatura não é prova nenhuma do cliente."""
        imagens, ignorados = selecionar_anexos_de_imagem([self._anexo(isInline=True)])
        self.assertEqual(imagens, [])
        self.assertEqual(ignorados, [], "inline não deve aparecer nem como ignorado")

    def test_tipo_nao_suportado_fica_ignorado(self) -> None:
        anexo = self._anexo(name="fatura.pdf", contentType="application/pdf")
        imagens, ignorados = selecionar_anexos_de_imagem([anexo])
        self.assertEqual(imagens, [])
        self.assertEqual(len(ignorados), 1)

    def test_imagem_grande_demais_fica_ignorada(self) -> None:
        anexo = self._anexo(size=20_000_000)
        imagens, ignorados = selecionar_anexos_de_imagem([anexo])
        self.assertEqual(imagens, [])
        self.assertEqual(len(ignorados), 1)

    def test_item_attachment_nao_e_foto_do_cliente(self) -> None:
        """Um email encaminhado como anexo, não uma fotografia."""
        anexo = self._anexo(**{"@odata.type": "#microsoft.graph.itemAttachment"})
        imagens, ignorados = selecionar_anexos_de_imagem([anexo])
        self.assertEqual(imagens, [])
        self.assertEqual(ignorados, [])

    def test_limite_de_imagens_por_email(self) -> None:
        anexos = [self._anexo(id=f"a{i}", name=f"foto{i}.jpg") for i in range(10)]
        imagens, _ = selecionar_anexos_de_imagem(anexos)
        self.assertEqual(len(imagens), 4)

    def test_nota_vazia_sem_ignorados(self) -> None:
        self.assertEqual(nota_anexos_ignorados([]), "")

    def test_nota_menciona_nome_e_quantidade(self) -> None:
        nota = nota_anexos_ignorados([self._anexo(name="relatorio.pdf")])
        self.assertIn("relatorio.pdf", nota)
        self.assertIn("1", nota)

    def test_video_vai_para_analise_sem_pedir_reenvio(self) -> None:
        """Regra do lojista, 25/10/2026: a equipa abre o vídeo, por isso nada se
        pede de novo (substitui a instrução de 22/08 de pedir fotos)."""
        nota = nota_anexos_ignorados(
            [self._anexo(name="problema.mov", contentType="video/quicktime")]
        )
        self.assertIn("vai passar para análise", nota)
        self.assertIn("não peças para reenviar", nota)
        self.assertNotIn("capturas de ecrã", nota)

    def test_video_e_outro_ficheiro_tem_as_duas_notas(self) -> None:
        nota = nota_anexos_ignorados([
            self._anexo(name="problema.mov", contentType="video/quicktime"),
            self._anexo(name="fatura.pdf", contentType="application/pdf"),
        ])
        self.assertIn("o vídeo vai passar para análise", nota)
        self.assertIn("fatura.pdf", nota)
        self.assertIn("vão passar para análise", nota)

    def test_anexo_em_falta_distingue_prova_de_dado(self) -> None:
        nota = nota_anexo_em_falta("Segue em anexo as fotografias dos fones")
        self.assertIn("vai passar para análise", nota)
        self.assertIn("IBAN", nota)


class SinaisDoPedido(unittest.TestCase):
    """Factos que o código já sabe, ditos ao modelo só quando se aplicam.
    Feedback do lojista de 24 a 29/09/2026. Todos falham para o lado seguro."""

    @staticmethod
    def _encomenda(**over: object) -> dict:
        base = {"name": "#71910", "fulfillment_status": None, "fulfillments": []}
        base.update(over)
        return base

    # --- Alteração de morada / ponto DPD -------------------------------

    def test_pedido_de_alteracao_e_reconhecido(self) -> None:
        for texto in ("Conseguiram alterar o ponto de recolha para Viseu?",
                      "Queria mudar a morada de entrega.",
                      "O ponto DPD Pickup já foi alterado?",
                      "Preciso de corrigir a morada da encomenda"):
            with self.subTest(texto):
                self.assertIn("fazer os possíveis", sinal_alteracao_entrega(texto, self._encomenda()))

    def test_outros_pedidos_nao_disparam(self) -> None:
        for texto in ("Quando chega a minha encomenda?",
                      "Qual é a morada da loja para a devolução?",
                      "Qual e a morada da loja para enviar a troca?",
                      "Quero trocar os fones por outros"):
            with self.subTest(texto):
                self.assertEqual(sinal_alteracao_entrega(texto, self._encomenda()), "")

    def test_sem_rastreio_diz_que_vao_tentar_sem_garantir(self) -> None:
        sinal = sinal_alteracao_entrega("Podem alterar a morada?", self._encomenda())
        self.assertIn("vão tentar alterar e fazer os possíveis", sinal)
        self.assertIn("Nunca digas que está garantido", sinal)
        self.assertIn("nem que ainda não foi expedida", sinal)
        self.assertIn("Cita o número da encomenda", sinal)

    def test_com_rastreio_nao_garante(self) -> None:
        enc = self._encomenda(fulfillment_status="fulfilled",
                              fulfillments=[{"tracking_number": "RR1"}])
        sinal = sinal_alteracao_entrega("Podem alterar a morada?", enc)
        self.assertIn("Não garantas", sinal)
        self.assertIn("fazer os possíveis", sinal)
        self.assertNotIn("vão tentar alterar e fazer os possíveis", sinal)

    def test_estado_desconhecido_nao_diz_nada(self) -> None:
        """Expedida sem código, parcial, cancelada, estado que não se conhece:
        nunca se diz "é possível" sem o dado que o prova."""
        for enc in (
            self._encomenda(fulfillment_status="fulfilled", fulfillments=[{"id": 1}]),
            self._encomenda(fulfillment_status="partial"),
            self._encomenda(fulfillment_status="restocked"),
            self._encomenda(cancelled_at="2026-09-20T10:00:00Z"),
        ):
            with self.subTest(enc):
                self.assertEqual(sinal_alteracao_entrega("Podem alterar a morada?", enc), "")

    def test_sem_dados_da_encomenda_nao_diz_nada(self) -> None:
        self.assertEqual(sinal_alteracao_entrega("Podem alterar a morada?", None), "")

    # --- Cliente não consegue rastrear ---------------------------------

    def test_nao_consegue_rastrear_e_reconhecido(self) -> None:
        for texto in ("Não consigo rastrear a minha encomenda, já passaram 48h",
                      "não consigo seguir a encomenda",
                      "O rastreio não funciona",
                      "Não estou a conseguir ver o rastreio",
                      "não dá para rastrear"):
            with self.subTest(texto):
                self.assertTrue(cliente_nao_consegue_rastrear(texto))

    def test_outras_frases_de_rastreio_nao_disparam(self) -> None:
        for texto in ("Quando recebo o código de rastreio?",
                      "Já tenho o rastreio, obrigado",
                      "Não consigo seguir as instruções da devolução",
                      "Já foi enviada?"):
            with self.subTest(texto):
                self.assertFalse(cliente_nao_consegue_rastrear(texto))

    def test_resumo_sem_rastreio_nao_leva_nada_dos_fulfillments(self) -> None:
        enc = {
            "name": "#73028", "created_at": "2026-09-25T10:00:00Z",
            "financial_status": "paid", "fulfillment_status": "fulfilled",
            "fulfillments": [{
                "tracking_number": "RR123456789PT", "tracking_company": "CTT",
                "tracking_url": "https://t.pt/RR123456789PT", "shipment_status": "in_transit",
            }],
        }
        resumo = resumir_encomenda(enc, sem_rastreio=True)
        for proibido in ("RR123456789PT", "CTT", "t.pt", "em trânsito", "Estado do envio"):
            self.assertNotIn(proibido, resumo)
        self.assertIn("#73028", resumo)
        self.assertIn("pago", resumo)
        # E o comportamento normal não mudou.
        self.assertIn("RR123456789PT", resumir_encomenda(enc))

    def test_sinal_de_rastreio_proibe_codigo_e_estado(self) -> None:
        self.assertIn("não os indiques", SINAL_SEM_RASTREIO)
        self.assertIn("vão analisar já o que se passa", SINAL_SEM_RASTREIO)

    # --- Repetição -----------------------------------------------------

    def test_linha_de_repeticao_so_a_partir_da_segunda(self) -> None:
        self.assertEqual(linha_repeticao(0), "")
        self.assertEqual(linha_repeticao(1), "")
        self.assertIn("já escreveu 2 vezes", linha_repeticao(2))

    # --- Anexos --------------------------------------------------------

    @staticmethod
    def _anexo(**over: object) -> dict:
        base = {"@odata.type": "#microsoft.graph.fileAttachment", "id": "a1",
                "name": "iban.pdf", "contentType": "application/pdf",
                "size": 0, "isInline": False}
        base.update(over)
        return base

    def test_anexo_com_zero_bytes_diz_que_esta_vazio(self) -> None:
        nota = nota_anexos_ignorados([self._anexo()])
        self.assertIn("VAZIO", nota)
        self.assertIn("iban.pdf", nota)
        self.assertIn("Nunca confirmes a receção", nota)
        self.assertNotIn("não foi possível processar", nota)

    def test_tamanho_desconhecido_nao_e_tratado_como_vazio(self) -> None:
        nota = nota_anexos_ignorados([self._anexo(size=None)])
        self.assertNotIn("VAZIO", nota)
        self.assertIn("não consegue abrir", nota)

    def test_vazio_e_ficheiro_normal_tem_as_duas_notas(self) -> None:
        nota = nota_anexos_ignorados([
            self._anexo(),
            self._anexo(name="fatura.pdf", size=90_000),
        ])
        self.assertIn("VAZIO", nota)
        self.assertIn("fatura.pdf", nota)

    def test_diz_que_anexou_sem_anexo_nenhum(self) -> None:
        for texto in ("Envio o IBAN em anexo para o reembolso",
                      "Segue anexo o comprovativo", "Já anexei as fotografias"):
            with self.subTest(texto):
                self.assertIn("não chegou nenhum anexo", nota_anexo_em_falta(texto))

    def test_sem_promessa_de_anexo_nao_diz_nada(self) -> None:
        for texto in ("Quando chega a minha encomenda?",
                      "O IBAN é PT50 0000 0000 0000 0000 0000 0"):
            with self.subTest(texto):
                self.assertEqual(nota_anexo_em_falta(texto), "")


class SinalExpedidaHoje(unittest.TestCase):
    """Código que a transportadora ainda não reconhece, numa encomenda expedida
    hoje (lojista, 22/10/2026). Só com a data de hoje provada pela Shopify."""

    HOJE = date(2026, 10, 21)

    @staticmethod
    def _enc(criado: str, **over: object) -> dict:
        f = {"id": 1, "tracking_number": "09810000000002O", "created_at": criado,
             "tracking_url": "https://t.pt/09810000000002O"}
        f.update(over)
        return {"name": "#73580", "fulfillment_status": "fulfilled", "fulfillments": [f]}

    def test_expedida_hoje_diz_para_aguardar_ate_ao_fim_do_dia(self) -> None:
        sinal = sinal_expedida_hoje(
            "O código de rastreio 09810000000002O não é reconhecido no site da DPD",
            self._enc("2026-10-21T09:30:00+01:00"), self.HOJE)
        self.assertIn("expedida hoje", sinal)
        self.assertIn("final do dia", sinal)
        self.assertIn("link de rastreio", sinal)

    def test_outro_dia_ou_sem_data_nao_diz_nada(self) -> None:
        texto = "O código de rastreio não é reconhecido"
        for criado in ("2026-10-20T09:30:00+01:00", "", None):
            with self.subTest(criado):
                self.assertEqual(sinal_expedida_hoje(texto, self._enc(criado), self.HOJE), "")

    def test_sem_queixa_de_rastreio_nao_diz_nada(self) -> None:
        enc = self._enc("2026-10-21T09:30:00+01:00")
        for texto in ("Quando chega a minha encomenda?", "O código de desconto não funciona"):
            with self.subTest(texto):
                self.assertEqual(sinal_expedida_hoje(texto, enc, self.HOJE), "")

    def test_sem_rastreio_nem_encomenda_nao_diz_nada(self) -> None:
        texto = "O rastreio não aparece"
        self.assertEqual(sinal_expedida_hoje(texto, None, self.HOJE), "")
        self.assertEqual(sinal_expedida_hoje(
            texto, self._enc("2026-10-21T09:30:00+01:00", tracking_number=None), self.HOJE), "")

    def test_expedida_hoje_deixa_ver_codigo_e_link(self) -> None:
        """Em vez do sinal de "sem rastreio", que retira código e link."""
        enc = self._enc("2026-10-21T09:30:00+01:00")
        sem_rastreio, sinais = sinais_da_encomenda(
            "Não consigo rastrear a encomenda", enc, 1, self.HOJE)
        self.assertFalse(sem_rastreio)
        self.assertEqual(len(sinais), 1)
        self.assertIn("expedida hoje", sinais[0])

    def test_outro_dia_mantem_o_sinal_de_sem_rastreio(self) -> None:
        enc = self._enc("2026-10-19T09:30:00+01:00")
        sem_rastreio, sinais = sinais_da_encomenda(
            "Não consigo rastrear a encomenda", enc, 1, self.HOJE)
        self.assertTrue(sem_rastreio)
        self.assertIn("não consegue rastrear", sinais[0])


class FiosIrmaos(unittest.TestCase):
    """O mesmo caso noutra conversa (Marta Exemplo, 30/09/2026). Tudo aqui é
    determinístico: nenhum destes testes chama o modelo. Falham todos para o
    lado de não ligar, e o que uma irmã traz nunca aumenta o fio."""

    CLIENTE = "cliente@gmail.com"

    @staticmethod
    def _atual(**over: object) -> dict:
        base = {"conversation_id": "conv-atual", "assunto": "Re: Inpods Pro 2 sem funcionar",
                "de": "cliente@gmail.com", "recebido": "2026-09-23T18:25:00Z"}
        base.update(over)
        return base

    @staticmethod
    def _do_cliente(conversa: str = "conv-irma", assunto: str = "Inpods Pro 2 sem funcionar",
                    recebido: str = "2026-09-21T08:02:00Z", de: str = "cliente@gmail.com") -> dict:
        return {"conversation_id": conversa, "assunto": assunto, "de": de, "recebido": recebido}

    @staticmethod
    def _m(em: str, de: str, texto: str, encomendas: tuple = ()) -> dict:
        return {"de": de, "em": em, "texto": texto, "encomendas": list(encomendas),
                "tem_anexos": False}

    # --- Assunto ---------------------------------------------------------

    def test_assunto_normalizado_ignora_prefixos_acentos_e_espacos(self) -> None:
        self.assertEqual(assunto_normalizado("RE: Fw:  Devolução   da Encomenda "),
                         assunto_normalizado("devolucao da encomenda"))

    # --- Candidatas (só metadados) ---------------------------------------

    def test_marta_a_conversa_irma_compativel_e_candidata(self) -> None:
        self.assertEqual(conversas_irmas(self._atual(), [self._do_cliente()]), ["conv-irma"])

    def test_outro_remetente_nao_e_candidato(self) -> None:
        self.assertEqual(conversas_irmas(
            self._atual(), [self._do_cliente(de="outra.pessoa@gmail.com")]), [])

    def test_assunto_parecido_mas_diferente_nao_liga(self) -> None:
        """Pro 4 não é Pro 2: igual, não parecido."""
        self.assertEqual(conversas_irmas(
            self._atual(), [self._do_cliente(assunto="Inpods Pro 4 sem funcionar")]), [])

    def test_irma_com_mais_de_21_dias_nao_liga(self) -> None:
        self.assertEqual(conversas_irmas(
            self._atual(), [self._do_cliente(recebido="2026-09-01T10:00:00Z")]), [])
        self.assertEqual(conversas_irmas(
            self._atual(), [self._do_cliente(recebido="2026-09-02T18:24:00Z")]), [])
        self.assertEqual(conversas_irmas(
            self._atual(), [self._do_cliente(recebido="2026-09-02T18:25:00Z")]), ["conv-irma"])

    def test_conversa_posterior_ou_a_propria_nao_ligam(self) -> None:
        self.assertEqual(conversas_irmas(
            self._atual(), [self._do_cliente(recebido="2026-09-29T04:00:00Z"),
                            self._do_cliente(conversa="conv-atual")]), [])

    def test_no_maximo_duas_irmas_as_mais_recentes(self) -> None:
        candidatas = [self._do_cliente(conversa=f"c{i}", recebido=f"2026-09-1{i}T10:00:00Z")
                      for i in range(2, 7)]
        self.assertEqual(conversas_irmas(self._atual(), candidatas), ["c6", "c5"])

    def test_dados_ilegiveis_nao_ligam(self) -> None:
        self.assertEqual(conversas_irmas(self._atual(recebido="lixo"), [self._do_cliente()]), [])
        self.assertEqual(conversas_irmas(self._atual(assunto=""), [self._do_cliente(assunto="")]), [])

    # --- O mesmo caso? (identificador determinístico) ---------------------

    def test_numero_de_encomenda_em_comum_liga(self) -> None:
        self.assertTrue(fio_do_mesmo_caso({"73111"}, {"73111"}))

    def test_sem_numero_nenhum_nao_liga_mesmo_com_o_assunto_igual(self) -> None:
        """Mesmo cliente + mesmo assunto + nenhum número (dois casos, duas
        encomendas): não há nada que os una, por isso não se ligam."""
        self.assertFalse(fio_do_mesmo_caso(set(), set()))

    def test_encomendas_diferentes_nao_ligam(self) -> None:
        self.assertFalse(fio_do_mesmo_caso({"73111"}, {"73000"}))

    def test_intersecao_parcial_nao_liga(self) -> None:
        """A irmã fala da 73111 e da 73000: os compromissos dela podem ser da
        73000, e não há forma de os separar."""
        self.assertFalse(fio_do_mesmo_caso({"73111"}, {"73111", "73000"}))
        self.assertFalse(fio_do_mesmo_caso({"73111", "73000"}, {"73111"}))
        self.assertFalse(fio_do_mesmo_caso({"73111", "73000"}, {"73111", "73000"}))

    def test_a_unica_compra_visivel_nao_e_identificador(self) -> None:
        """A Shopify pode não ver as encomendas antigas: "encontrei uma" não é
        "o cliente só tem uma". fio_do_mesmo_caso já nem aceita esse argumento."""
        self.assertFalse(fio_do_mesmo_caso(set(), set()))
        with self.assertRaises(TypeError):
            fio_do_mesmo_caso(set(), set(), "71742")  # type: ignore[call-arg]

    def test_um_lado_sem_numero_nao_liga(self) -> None:
        self.assertFalse(fio_do_mesmo_caso({"71742"}, set()))
        self.assertFalse(fio_do_mesmo_caso(set(), {"71742"}))

    # --- Combinar o fio, sem o aumentar ----------------------------------

    def _fio_atual(self, n: int) -> list[dict]:
        return [self._m(f"2026-09-22 {10 + i:02d}:00",
                        self.CLIENTE if i % 2 == 0 else CAIXA, f"atual {i}") for i in range(n)]

    def test_sem_irma_o_fio_fica_exatamente_igual(self) -> None:
        atuais = self._fio_atual(8)
        self.assertIs(combinar_historico(atuais, [], 8, CAIXA), atuais)
        so_do_cliente = [self._m("2026-09-21 07:00", self.CLIENTE, "eu")]
        self.assertIs(combinar_historico(atuais, so_do_cliente, 8, CAIXA), atuais)

    def test_a_irma_nunca_aumenta_o_numero_de_mensagens(self) -> None:
        irma = [self._m(f"2026-09-21 0{i}:00", CAIXA, f"irmã {i} €") for i in range(6)]
        for n_atuais in range(0, 12):
            for quantas in (4, 8):
                atuais = self._fio_atual(n_atuais)[-quantas:]
                saida = combinar_historico(atuais, irma, quantas, CAIXA)
                self.assertLessEqual(len(saida), max(len(atuais), quantas))
                self.assertLessEqual(len(saida), quantas)

    def test_fio_cheio_a_irma_desloca_so_as_mais_antigas_e_no_maximo_duas(self) -> None:
        atuais = self._fio_atual(8)
        irma = [self._m(f"2026-09-21 0{i}:00", CAIXA, f"irmã {i}") for i in range(5)]
        saida = combinar_historico(atuais, irma, 8, CAIXA)
        self.assertEqual(len(saida), 8)
        self.assertEqual(sum(1 for m in saida if m.get("irma")), 2)
        # a atual manda: ficam as seis mais recentes, na mesma ordem
        self.assertEqual([m["texto"] for m in saida if not m.get("irma")],
                         [f"atual {i}" for i in range(2, 8)])

    def test_com_lugares_livres_nada_da_atual_e_deslocado_e_as_irmas_sao_duas(self) -> None:
        atuais = self._fio_atual(3)
        irma = [self._m(f"2026-09-21 0{i}:00", CAIXA, f"irmã {i}") for i in range(6)]
        saida = combinar_historico(atuais, irma, 8, CAIXA)
        self.assertEqual([m["texto"] for m in saida if not m.get("irma")],
                         [m["texto"] for m in atuais])
        self.assertEqual(sum(1 for m in saida if m.get("irma")), 2)
        self.assertEqual(len(saida), 5)

    def test_conversa_nova_sem_historico_recebe_no_maximo_duas(self) -> None:
        irma = [self._m(f"2026-09-21 0{i}:00", CAIXA, f"irmã {i} €") for i in range(6)]
        self.assertEqual(len(combinar_historico([], irma, 8, CAIXA)), 2)

    def test_a_irma_preferida_e_a_que_assume_alguma_coisa(self) -> None:
        irma = [self._m("2026-09-21 09:00", CAIXA, "Obrigado pela mensagem, ficamos a aguardar."),
                self._m("2026-09-21 07:35", CAIXA, "Vamos enviar gratuitamente um artigo adicional."),
                self._m("2026-09-21 08:00", CAIXA, "Vamos verificar."),
                self._m("2026-09-21 08:30", CAIXA, "O crédito de 20€ fica na conta.")]
        saida = combinar_historico(self._fio_atual(8), irma, 8, CAIXA)
        textos = [m["texto"] for m in saida if m.get("irma")]
        self.assertEqual(textos, ["Vamos enviar gratuitamente um artigo adicional.",
                                  "O crédito de 20€ fica na conta."])

    def test_o_limite_de_caracteres_por_mensagem_nao_muda(self) -> None:
        """O corte a THREAD_CHARS é feito por Graph.historico(), antes daqui: as
        mensagens da irmã já chegam com o mesmo teto e não se lhes acrescenta texto."""
        irma = [self._m("2026-09-21 07:35", CAIXA, "x" * 400 + " €")]
        saida = combinar_historico(self._fio_atual(8), irma, 8, CAIXA)
        self.assertEqual(next(m for m in saida if m.get("irma"))["texto"], irma[0]["texto"])

    def test_atual_vence_a_irma_contraditoria(self) -> None:
        atuais = [self._m("2026-09-22 10:00", CAIXA, "O combinado é o vale de 20€.")]
        irma = [self._m("2026-09-21 07:35", CAIXA, "Vamos enviar um artigo até 20€.")]
        saida = combinar_historico(atuais, irma, 8, CAIXA)
        self.assertEqual([m["texto"] for m in saida],
                         ["Vamos enviar um artigo até 20€.", "O combinado é o vale de 20€."])
        self.assertTrue(saida[0]["irma"])
        self.assertNotIn("irma", saida[1])
        self.assertIn("(fio anterior)", resumir_historico(saida, CAIXA).split("\n")[0])
        self.assertNotIn("(fio anterior)", resumir_historico(saida, CAIXA).split("\n")[1])

    # --- Compromissos ----------------------------------------------------

    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)

    def test_marta_compromisso_da_irma_chega_ao_caso(self) -> None:
        gravar_compromisso(self.con, "conv-irma", "outro",
                           "artigo adicional gratuito na próxima encomenda", "pendente", "")
        c = compromissos_do_fio(self.con, "conv-atual", ("conv-irma",))
        self.assertEqual(len(c), 1)
        self.assertTrue(c[0]["irma"])
        self.assertIn("numa conversa anterior do mesmo caso", resumir_compromissos(c))

    def test_compromisso_de_conversa_nao_ligada_nao_atravessa(self) -> None:
        """Mesmo cliente, outra encomenda: a conversa não foi ligada, por isso
        o compromisso dela não entra."""
        gravar_compromisso(self.con, "conv-outra-encomenda", "reembolso",
                           "reembolso da encomenda 73000", "pendente", "")
        self.assertEqual(compromissos_do_fio(self.con, "conv-atual"), [])
        self.assertEqual(compromissos_do_fio(self.con, "conv-atual", ()), [])

    def _marcar(self, conversa: str, tipo: str, atualizado_em: str) -> None:
        self.con.execute("UPDATE compromissos SET atualizado_em = ? "
                         "WHERE conversation_id = ? AND tipo = ?", (atualizado_em, conversa, tipo))
        self.con.commit()

    def test_concluido_recente_na_irma_vence_o_pendente_antigo_da_atual(self) -> None:
        """A: envio pendente antigo. B: envio concluído mais recente. Chega um
        email novo em A: o concluído prevalece e o pendente antigo não volta."""
        gravar_compromisso(self.con, "conv-A", "envio", "vai seguir", "pendente", "")
        gravar_compromisso(self.con, "conv-B", "envio", "já seguiu", "concluido", "")
        self._marcar("conv-A", "envio", "2026-09-20T10:00:00Z")
        self._marcar("conv-B", "envio", "2026-09-22T10:00:00Z")
        self.assertEqual(compromissos_do_fio(self.con, "conv-A", ("conv-B",)), [])

    def test_a_atual_mais_recente_vence_a_irma(self) -> None:
        gravar_compromisso(self.con, "conv-A", "envio", "vai seguir", "pendente", "")
        gravar_compromisso(self.con, "conv-B", "envio", "já seguiu", "concluido", "")
        self._marcar("conv-A", "envio", "2026-09-22T10:00:00Z")
        self._marcar("conv-B", "envio", "2026-09-20T10:00:00Z")
        c = compromissos_do_fio(self.con, "conv-A", ("conv-B",))
        self.assertEqual([(x["descricao"], x["irma"]) for x in c], [("vai seguir", False)])

    def test_pendente_mais_recente_na_irma_vence_o_concluido_antigo_da_atual(self) -> None:
        gravar_compromisso(self.con, "conv-A", "envio", "já seguiu", "concluido", "")
        gravar_compromisso(self.con, "conv-B", "envio", "novo envio", "pendente", "")
        self._marcar("conv-A", "envio", "2026-09-20T10:00:00Z")
        self._marcar("conv-B", "envio", "2026-09-22T10:00:00Z")
        c = compromissos_do_fio(self.con, "conv-A", ("conv-B",))
        self.assertEqual([(x["descricao"], x["irma"]) for x in c], [("novo envio", True)])

    def test_com_a_mesma_atualizacao_a_atual_desempata(self) -> None:
        gravar_compromisso(self.con, "conv-A", "envio", "da atual", "pendente", "")
        gravar_compromisso(self.con, "conv-B", "envio", "da irmã", "pendente", "")
        self._marcar("conv-A", "envio", "2026-09-22T10:00:00Z")
        self._marcar("conv-B", "envio", "2026-09-22T10:00:00Z")
        c = compromissos_do_fio(self.con, "conv-A", ("conv-B",))
        self.assertEqual([x["descricao"] for x in c], ["da atual"])

    def test_tipos_diferentes_nao_se_afetam_pela_precedencia(self) -> None:
        gravar_compromisso(self.con, "conv-A", "envio", "vai seguir", "pendente", "")
        gravar_compromisso(self.con, "conv-B", "reembolso", "20€", "concluido", "")
        self._marcar("conv-B", "reembolso", "2026-09-25T10:00:00Z")
        c = compromissos_do_fio(self.con, "conv-A", ("conv-B",))
        self.assertEqual([x["tipo"] for x in c], ["envio"])

    def test_tipos_diferentes_somam_e_sem_irmas_fica_como_antes(self) -> None:
        gravar_compromisso(self.con, "conv-irma", "reembolso", "20€", "pendente", "")
        gravar_compromisso(self.con, "conv-atual", "envio", "vai seguir", "pendente", "")
        self.assertEqual(sorted(x["tipo"] for x in
                                compromissos_do_fio(self.con, "conv-atual", ("conv-irma",))),
                         ["envio", "reembolso"])
        self.assertEqual([x["tipo"] for x in compromissos_do_fio(self.con, "conv-atual")],
                         ["envio"])

    def test_a_propria_conversa_na_lista_de_irmas_nao_duplica(self) -> None:
        gravar_compromisso(self.con, "conv-atual", "envio", "vai seguir", "pendente", "")
        self.assertEqual(len(compromissos_do_fio(self.con, "conv-atual", ("conv-atual", ""))), 1)


class ClienteFalso:
    """Só regista o que decidir() lhe pede, para testar a forma da mensagem
    sem gastar créditos nem depender da rede. O que o modelo decide perante
    uma imagem a sério é testado pelo eval, com fixtures em eval/fixtures/.

    Aceita um dicionário só (a mesma resposta em toda a chamada -- serve
    quando "acao" nunca é "escalar", e por isso decidir() só chama uma vez) ou
    uma lista (uma resposta por chamada, pela ordem: núcleo primeiro, dossiê
    a seguir se escalar).
    """

    def __init__(self, resposta: dict | list[dict], rebenta: bool = False) -> None:
        self.pedidos: list[dict] = []
        self._respostas = resposta if isinstance(resposta, list) else None
        self._resposta_unica = None if isinstance(resposta, list) else resposta
        self._rebenta = rebenta
        self.messages = self

    def create(self, **kwargs: object) -> object:
        self.pedidos.append(kwargs)
        if self._rebenta:
            raise RuntimeError("Anthropic 529: sobrecarregado")
        if self._respostas is not None:
            resposta = self._respostas[len(self.pedidos) - 1]
        else:
            resposta = self._resposta_unica
        bloco = type("Bloco", (), {"type": "text", "text": json.dumps(resposta)})()
        return type("Resposta", (), {"content": [bloco]})()


class DecidirComImagens(unittest.TestCase):
    _DECISAO_SIMPLES = {"acao": "saltar", "motivo": "x", "corpo": "", "categoria": "OUTRO"}

    def test_sem_imagens_envia_string_simples(self) -> None:
        cliente = ClienteFalso(self._DECISAO_SIMPLES)
        decidir(cliente, cfg(), "prompt", msg())
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIsInstance(conteudo, str)

    def test_com_imagens_envia_bloco_de_texto_mais_imagem(self) -> None:
        cliente = ClienteFalso(self._DECISAO_SIMPLES)
        imagens = ({"media_type": "image/png", "data": "dadosbase64"},)
        decidir(cliente, cfg(), "prompt", msg(), imagens=imagens)
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIsInstance(conteudo, list)
        self.assertEqual(conteudo[0]["type"], "text")
        self.assertEqual(conteudo[1], {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": "dadosbase64"},
        })

    def test_ttl_da_cache_vem_da_config(self) -> None:
        """O eval poe CACHE_TTL=5m para nao pagar 2x a escrita de um prefixo
        de ~55K tokens que so precisa de durar os dois minutos da corrida. Se
        o valor deixar de chegar ao pedido, a poupanca desaparece em silencio
        e a fatura e o unico sitio onde isso aparece."""
        cliente = ClienteFalso(self._DECISAO_SIMPLES)
        decidir(cliente, cfg(cache_ttl="5m"), "prompt", msg())
        sistema = cliente.pedidos[0]["system"][0]
        self.assertEqual(sistema["cache_control"], {"type": "ephemeral", "ttl": "5m"})

    def test_ttl_da_cache_por_omissao_e_o_da_producao(self) -> None:
        cliente = ClienteFalso(self._DECISAO_SIMPLES)
        decidir(cliente, cfg(), "prompt", msg())
        self.assertEqual(cliente.pedidos[0]["system"][0]["cache_control"]["ttl"], "1h")

    def test_nota_de_anexos_ignorados_entra_no_pedido(self) -> None:
        cliente = ClienteFalso(self._DECISAO_SIMPLES)
        decidir(cliente, cfg(), "prompt", msg(), nota_anexos="\n\nFicheiro não processado.")
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIn("Ficheiro não processado", conteudo)


class HistoricoDoFio(unittest.TestCase):
    def test_marca_quem_falou(self) -> None:
        saida = resumir_historico(
            [
                {"de": "cliente@gmail.com", "em": "2026-08-13 14:01", "texto": "já tem novidade?"},
                {"de": CAIXA, "em": "2026-08-13 20:00", "texto": "seguem 2 novas unidades"},
            ],
            CAIXA,
        )
        self.assertIn("CLIENTE: já tem novidade?", saida)
        self.assertIn("LOJA: seguem 2 novas unidades", saida)

    def test_remetente_vazio_conta_como_loja(self) -> None:
        saida = resumir_historico(
            [{"de": "", "em": "2026-08-13 20:00", "texto": "resposta da loja"}], CAIXA
        )
        self.assertIn("LOJA:", saida)

    def test_anexo_no_fio_e_assinalado(self) -> None:
        """A 03/09/2026 a loja mandou o código da encomenda num print. O
        cliente respondeu a seguir e o assistente ofereceu-se para "verificar
        internamente" uma coisa enviada uma mensagem antes. A imagem não vai
        para o modelo, mas a existência dela tem de ir."""
        saida = resumir_historico(
            [{"de": CAIXA, "em": "2026-09-03 15:36",
              "texto": "Segue o código da encomenda.", "tem_anexos": True}],
            CAIXA,
        )
        self.assertIn("Segue o código da encomenda.", saida)
        self.assertIn("levava um anexo", saida)

    def test_mensagem_so_com_anexo_nao_desaparece_do_fio(self) -> None:
        """O caso pior: um print sem texto nenhum. Sem a marca, a linha
        desaparecia do histórico e o modelo respondia como se nada tivesse
        sido enviado."""
        saida = resumir_historico(
            [{"de": CAIXA, "em": "2026-09-03 15:36", "texto": "", "tem_anexos": True}],
            CAIXA,
        )
        self.assertIn("LOJA:", saida)
        self.assertIn("levava um anexo", saida)

    def test_mensagem_sem_texto_e_sem_anexo_continua_a_ser_omitida(self) -> None:
        self.assertEqual(
            resumir_historico(
                [{"de": CAIXA, "em": "2026-09-03 15:36", "texto": ""}], CAIXA
            ),
            "",
        )

    def test_nome_distinto_do_exchange_conta_como_loja(self) -> None:
        """Achado num fio real: a resposta da loja aparecia como CLIENTE.

        O Graph devolve por vezes o X.500 do Exchange em vez do SMTP nas
        mensagens enviadas pela própria caixa. Sem isto, o modelo podia
        atribuir ao cliente compromissos que a loja assumiu.
        """
        saida = resumir_historico(
            [{
                "de": "/o=exchangelabs/ou=exchange administrative group/cn=abc",
                "em": "2026-08-12 14:32",
                "texto": "Alô! Amanhã :)",
            }],
            CAIXA,
        )
        self.assertIn("LOJA: Alô! Amanhã", saida)
        self.assertNotIn("CLIENTE", saida)

    def test_colega_do_mesmo_dominio_conta_como_loja(self) -> None:
        saida = resumir_historico(
            [{"de": f"geral@{CAIXA.partition('@')[2]}", "em": "2026-08-13 10:00",
              "texto": "seguimos amanhã"}],
            CAIXA,
        )
        self.assertIn("LOJA:", saida)

    def test_cliente_continua_a_ser_cliente(self) -> None:
        saida = resumir_historico(
            [{"de": "pessoa@gmail.com", "em": "2026-08-13 10:00", "texto": "olá"}], CAIXA
        )
        self.assertIn("CLIENTE:", saida)

    def test_fio_vazio(self) -> None:
        self.assertEqual(resumir_historico([], CAIXA), "")

    def test_ignora_mensagens_sem_texto(self) -> None:
        saida = resumir_historico(
            [
                {"de": "cliente@gmail.com", "em": "2026-08-13 14:01", "texto": "   "},
                {"de": "cliente@gmail.com", "em": "2026-08-13 15:00", "texto": "obrigado"},
            ],
            CAIXA,
        )
        self.assertEqual(len(saida.strip().split("\n")), 1)

    def test_achata_quebras_de_linha(self) -> None:
        saida = resumir_historico(
            [{"de": "c@x.pt", "em": "2026-08-13 14:01", "texto": "olá\n\nboa tarde"}], CAIXA
        )
        self.assertNotIn("\n\n", saida)
        self.assertIn("olá boa tarde", saida)


class ShopifyFalsa:
    """Dublê da Shopify. Não há rede nos testes."""

    def __init__(self, por_numero=None, por_email=None, rebenta=False, data_entrega=None):
        self._numero = por_numero or []
        self._email = por_email or []
        self._rebenta = rebenta
        self._data_entrega = data_entrega
        self.chamadas = []

    def por_numero(self, numero):
        self.chamadas.append(("numero", numero))
        if self._rebenta:
            raise RuntimeError("Shopify 500")
        return list(self._numero)

    def por_email(self, email):
        self.chamadas.append(("email", email))
        if self._rebenta:
            raise RuntimeError("Shopify 500")
        return list(self._email)

    def encomenda(self, numero, email_remetente):
        """Modo de compatibilidade (ENABLE_ORDER_IDENTITY_RESOLUTION=false):
        espelha Shopify.encomenda() -- número mais email exato da compra,
        sobre os mesmos resultados de por_numero()."""
        self.chamadas.append(("encomenda", numero, email_remetente))
        if self._rebenta:
            raise RuntimeError("Shopify 500")
        for enc in self._numero:
            if emails_iguais(enc.get("email"), email_remetente) or emails_iguais(
                enc.get("contact_email"), email_remetente
            ):
                return enc
        return None

    def data_entrega(self, order_id, fulfillment_id):
        self.chamadas.append(("data_entrega", order_id, fulfillment_id))
        if self._rebenta:
            raise RuntimeError("Shopify 500")
        return self._data_entrega


def encomenda_falsa(**over):
    base = {
        "name": "#71910",
        "email": "cliente@gmail.com",
        "created_at": "2026-08-10T10:00:00Z",
        "financial_status": "paid",
        "fulfillment_status": "fulfilled",
        "fulfillments": [],
        "customer": {"first_name": "Marta", "last_name": "Pinho", "phone": None},
        "shipping_address": {"zip": "2620-537", "phone": None},
    }
    base.update(over)
    return base


class ResolucaoDeIdentidade(unittest.TestCase):
    """A regra mais cara de violar: nunca mostrar a encomenda de outra pessoa."""

    def test_numero_e_email_da_compra_e_exata(self) -> None:
        s = ShopifyFalsa(por_numero=[encomenda_falsa()])
        r = resolver_encomenda(s, msg(de="cliente@gmail.com"), "", "71910")
        self.assertEqual(r.confianca, "exata")
        self.assertTrue(r.pode_revelar)

    def test_numero_com_email_diferente_sem_indicios_nao_revela(self) -> None:
        # O caso perigoso: o número não é segredo, qualquer um o pode citar.
        s = ShopifyFalsa(por_numero=[encomenda_falsa()])
        r = resolver_encomenda(s, msg(de="outra.pessoa@gmail.com"), "", "71910")
        self.assertEqual(r.confianca, "media")
        self.assertFalse(r.pode_revelar)

    def test_numero_com_email_diferente_mas_nome_completo_bate(self) -> None:
        s = ShopifyFalsa(por_numero=[encomenda_falsa()])
        m = msg(de="marta.p@outro.pt", nome="Marta Pinho")
        r = resolver_encomenda(s, m, "", "71910")
        self.assertEqual(r.confianca, "alta")
        self.assertTrue(r.pode_revelar)
        self.assertIn("nome_completo_do_remetente", r.razoes)

    def test_primeiro_nome_sozinho_nao_chega(self) -> None:
        s = ShopifyFalsa(por_numero=[encomenda_falsa()])
        m = msg(de="marta@outro.pt", nome="Marta")
        r = resolver_encomenda(s, m, "", "71910")
        self.assertFalse(r.pode_revelar)

    def test_codigo_postal_no_texto_conta_como_indicio(self) -> None:
        s = ShopifyFalsa(por_numero=[encomenda_falsa()])
        m = msg(de="outro@gmail.com", nome="X", corpo="moro no 2620-537, é essa")
        r = resolver_encomenda(s, m, "", "71910")
        self.assertEqual(r.confianca, "alta")
        self.assertIn("codigo_postal_no_texto", r.razoes)

    def test_telefone_no_texto_conta_como_indicio(self) -> None:
        enc = encomenda_falsa(customer={"first_name": "A", "last_name": "B",
                                        "phone": "+351 912345678"})
        s = ShopifyFalsa(por_numero=[enc])
        m = msg(de="outro@gmail.com", nome="X", corpo="o meu contacto e 912345678")
        r = resolver_encomenda(s, m, "", "71910")
        self.assertEqual(r.confianca, "alta")

    def test_varios_candidatos_nunca_escolhe(self) -> None:
        s = ShopifyFalsa(por_numero=[encomenda_falsa(), encomenda_falsa(name="#71911")])
        r = resolver_encomenda(s, msg(de="cliente@gmail.com"), "", "71910")
        self.assertIsNone(r.encomenda)
        self.assertFalse(r.pode_revelar)
        self.assertIn("varios_candidatos", r.razoes)

    def test_varios_candidatos_com_email_a_bater_leva_opcoes(self) -> None:
        """O email do remetente confirma que são todas dele -- diferente do
        caso sem nenhum email a bater, aqui há uma lista segura (número +
        data) para o cliente escolher, em vez do silêncio total."""
        s = ShopifyFalsa(por_numero=[
            encomenda_falsa(name="#71910", created_at="2026-08-10T10:00:00Z"),
            encomenda_falsa(name="#71910", created_at="2026-08-20T10:00:00Z"),
        ])
        r = resolver_encomenda(s, msg(de="cliente@gmail.com"), "", "71910")
        self.assertFalse(r.pode_revelar)
        self.assertEqual(r.opcoes, (("#71910", "2026-08-10"), ("#71910", "2026-08-20")))

    def test_varios_candidatos_sem_email_a_bater_nao_leva_opcoes(self) -> None:
        s = ShopifyFalsa(por_numero=[
            encomenda_falsa(name="#71910", email="a@a.pt"),
            encomenda_falsa(name="#71910", email="b@b.pt"),
        ])
        r = resolver_encomenda(s, msg(de="curioso@gmail.com"), "", "71910")
        self.assertFalse(r.pode_revelar)
        self.assertEqual(r.opcoes, ())

    def test_sem_numero_mas_email_com_uma_encomenda(self) -> None:
        # Capacidade nova: antes disto, sem número nunca se procurava.
        s = ShopifyFalsa(por_email=[encomenda_falsa()])
        r = resolver_encomenda(s, msg(de="cliente@gmail.com"), "", None)
        self.assertEqual(r.confianca, "alta")
        self.assertTrue(r.pode_revelar)

    def test_sem_numero_e_email_com_varias_encomendas_escala(self) -> None:
        s = ShopifyFalsa(por_email=[encomenda_falsa(), encomenda_falsa(name="#72000")])
        r = resolver_encomenda(s, msg(de="cliente@gmail.com"), "", None)
        self.assertIsNone(r.encomenda)
        self.assertFalse(r.pode_revelar)
        # O email já é a prova de identidade (é o que revela quando há só uma
        # correspondência) -- ter mais do que uma leva às opções, não ao
        # silêncio total do "media" ou do número sem email a bater.
        self.assertEqual(r.opcoes, (("#71910", "2026-08-10"), ("#72000", "2026-08-10")))

    def test_sem_numero_e_email_desconhecido(self) -> None:
        s = ShopifyFalsa()
        r = resolver_encomenda(s, msg(de="ninguem@gmail.com"), "", None)
        self.assertIsNone(r.encomenda)
        self.assertEqual(r.confianca, "nenhuma")

    def test_numero_sem_correspondencia(self) -> None:
        s = ShopifyFalsa(por_numero=[])
        r = resolver_encomenda(s, msg(de="cliente@gmail.com"), "", "99999")
        self.assertIsNone(r.encomenda)
        self.assertIn("numero_sem_correspondencia", r.razoes)

    def test_contact_email_tambem_conta_como_exato(self) -> None:
        enc = encomenda_falsa(email="", contact_email="cliente@gmail.com")
        s = ShopifyFalsa(por_numero=[enc])
        r = resolver_encomenda(s, msg(de="cliente@gmail.com"), "", "71910")
        self.assertEqual(r.confianca, "exata")

    def test_numero_vindo_do_historico_do_fio(self) -> None:
        s = ShopifyFalsa(por_numero=[encomenda_falsa()])
        m = msg(de="cliente@gmail.com", corpo="e quando envia?")
        r = resolver_encomenda(s, m, "[LOJA] sobre a encomenda 71910", "71910")
        self.assertTrue(r.pode_revelar)


class EmailsIguais(unittest.TestCase):
    def test_ignora_maiusculas_e_espacos(self) -> None:
        self.assertTrue(emails_iguais(" Cliente@Gmail.com ", "cliente@gmail.com"))

    def test_vazio_nunca_e_igual(self) -> None:
        self.assertFalse(emails_iguais("", ""))
        self.assertFalse(emails_iguais(None, "a@b.pt"))


class Taxonomia(unittest.TestCase):
    def test_categorias_sao_unicas_e_maiusculas(self) -> None:
        self.assertEqual(len(CATEGORIAS), len(set(CATEGORIAS)))
        for c in CATEGORIAS:
            self.assertEqual(c, c.upper())

    def test_outro_existe_como_escape(self) -> None:
        self.assertIn("OUTRO", CATEGORIAS)


class Registo(unittest.TestCase):
    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        # LIFO: a ligação fecha antes de o Windows tentar apagar o ficheiro.
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)

    def test_cursor_comeca_vazio(self) -> None:
        self.assertEqual(cursor_atual(self.con), "")

    def test_registar_e_reler(self) -> None:
        m = msg()
        self.assertFalse(ja_processado(self.con, m["message_id"]))
        registar(self.con, m, "rascunhar", "sabia responder", "Boa tarde,")
        self.assertTrue(ja_processado(self.con, m["message_id"]))
        self.assertEqual(cursor_atual(self.con), "2026-08-06T10:00:00Z")

    def test_a_chave_e_o_message_id_nao_o_id_do_graph(self) -> None:
        """O id do Graph muda quando alguém arruma o email; o Message-ID não."""
        registar(self.con, msg(), "saltar", "newsletter", "")
        movido = msg(id="AAMk-arquivo")
        self.assertNotEqual(movido["id"], msg()["id"])
        self.assertTrue(ja_processado(self.con, movido["message_id"]))

    def test_mensagem_diferente_nao_se_confunde(self) -> None:
        registar(self.con, msg(), "saltar", "newsletter", "")
        self.assertFalse(ja_processado(self.con, "<outro@mail.com>"))

    def test_cursor_nunca_anda_para_tras(self) -> None:
        registar(self.con, msg(recebido="2026-08-06T12:00:00Z"), "saltar", "x", "")
        registar(
            self.con,
            msg(message_id="<b@x>", recebido="2026-08-06T09:00:00Z"),
            "saltar", "x", "",
        )
        self.assertEqual(cursor_atual(self.con), "2026-08-06T12:00:00Z")

    def test_guarda_o_corpo_para_medir_deriva(self) -> None:
        registar(self.con, msg(), "rascunhar", "ok", "Boa tarde, as entregas...")
        linha = self.con.execute("SELECT acao, corpo FROM processados").fetchone()
        self.assertEqual(linha[0], "rascunhar")
        self.assertIn("entregas", linha[1])


class CursorSeguro(unittest.TestCase):
    """Uma falha a meio do lote não pode deixar o cursor à frente dela.

    O registar() de uma mensagem posterior empurrava o cursor para diante da
    que falhou, e a passagem seguinte -- que só pede o que veio depois do
    cursor -- nunca mais a via: sem rascunho, sem categoria e sem registo.
    """

    INICIAL = "2026-08-06T08:00:00Z"

    def test_sem_falhas_avanca_ate_a_ultima(self) -> None:
        seguro = cursor_seguro(self.INICIAL, [
            ("2026-08-06T10:00:00Z", "rascunhado"),
            ("2026-08-06T10:01:00Z", "escalado"),
            ("2026-08-06T10:02:00Z", "saltado"),
        ])
        self.assertEqual(seguro, "2026-08-06T10:02:00Z")

    def test_falha_a_meio_para_antes_dela(self) -> None:
        """O caso que perdia o email: falha às 10:01, sucesso às 10:02."""
        seguro = cursor_seguro(self.INICIAL, [
            ("2026-08-06T10:00:00Z", "rascunhado"),
            ("2026-08-06T10:01:00Z", "falhado"),
            ("2026-08-06T10:02:00Z", "escalado"),
        ])
        # Tem de ficar ANTES das 10:01, para essa voltar a aparecer.
        self.assertEqual(seguro, "2026-08-06T10:00:00Z")
        self.assertLess(seguro, "2026-08-06T10:01:00Z")

    def test_falha_na_primeira_nao_avanca_nada(self) -> None:
        seguro = cursor_seguro(self.INICIAL, [
            ("2026-08-06T10:00:00Z", "falhado"),
            ("2026-08-06T10:01:00Z", "rascunhado"),
        ])
        self.assertEqual(seguro, self.INICIAL)

    def test_duas_falhas_para_na_mais_antiga(self) -> None:
        seguro = cursor_seguro(self.INICIAL, [
            ("2026-08-06T10:00:00Z", "escalado"),
            ("2026-08-06T10:01:00Z", "falhado"),
            ("2026-08-06T10:02:00Z", "falhado"),
        ])
        self.assertEqual(seguro, "2026-08-06T10:00:00Z")

    def test_repetido_conta_como_tratado(self) -> None:
        """Já está no registo; passar à frente dele não perde nada."""
        seguro = cursor_seguro(self.INICIAL, [
            ("2026-08-06T10:00:00Z", "repetido"),
            ("2026-08-06T10:01:00Z", "rascunhado"),
        ])
        self.assertEqual(seguro, "2026-08-06T10:01:00Z")

    def test_lote_vazio_deixa_o_cursor_quieto(self) -> None:
        self.assertEqual(cursor_seguro(self.INICIAL, []), self.INICIAL)

    def test_nunca_recua_para_antes_do_cursor_inicial(self) -> None:
        """Defesa contra ordem inesperada do Graph: uma mensagem mais antiga
        que o cursor não o pode puxar para trás."""
        seguro = cursor_seguro(self.INICIAL, [
            ("2026-08-06T07:00:00Z", "saltado"),
            ("2026-08-06T09:00:00Z", "rascunhado"),
        ])
        self.assertEqual(seguro, "2026-08-06T09:00:00Z")


class GraphFalso:
    """Dublê de Graph. Cada método aceita uma exceção para levantar em vez do
    resultado normal -- o que chega mais perto de como cada chamada real
    falha (RuntimeError com o código HTTP no texto). self.chamadas regista
    tudo o que foi invocado, na ordem, para os testes verificarem o que
    processar() decidiu chamar.
    """

    # Estático de verdade em Graph; delega em vez de duplicar a conversão.
    _converter = staticmethod(Graph._converter)

    def __init__(
        self,
        resultado: Exception | None = None,
        detalhe: Exception | None = None,
        anexos: list[dict] | Exception | None = None,
        conteudo_anexo: bytes | Exception = b"",
        historico: list[dict] | Exception | None = None,
        rascunho_id: str = "AAMk-fake",
        criar_rascunho: Exception | None = None,
        marcar: Exception | None = None,
        detalhe_rascunho: dict | None | Exception = "omisso",
        pedir_respostas: dict[str, dict] | None = None,
        do_cliente: list[dict] | Exception | None = None,
        fios: dict[str, list[dict]] | None = None,
        do_cliente_completo: bool = True,
        fios_completos: dict[str, bool] | None = None,
        numeros_fio: set[str] | Exception | None = None,
        fio_atual_completo: bool = True,
    ) -> None:
        # Fios-irmãos: as mensagens que o remetente escreveu antes (metadados)
        # e o fio de cada conversa candidata, por conversation_id.
        self._do_cliente = do_cliente if do_cliente is not None else []
        self._do_cliente_completo = do_cliente_completo
        self._numeros_fio = numeros_fio
        self._fio_atual_completo = fio_atual_completo
        self._fios = fios or {}
        self._fios_completos = fios_completos or {}
        # `resultado`: usado só por verificar_restricao_diaria() via _pedir()
        # -- None simula sucesso (200, a caixa foi lida, o cenário mau).
        self._resultado = resultado
        self._detalhe = detalhe
        self._anexos = anexos if anexos is not None else []
        self._conteudo_anexo = conteudo_anexo
        self._historico = historico if historico is not None else []
        self._rascunho_id = rascunho_id
        self._erro_criar_rascunho = criar_rascunho
        self._erro_marcar = marcar
        # "omisso" (sentinela) em vez de None, porque None é uma resposta
        # válida de detalhe_rascunho() (mensagem apagada).
        self._detalhe_rascunho = detalhe_rascunho
        self._pedir_respostas = pedir_respostas or {}
        # Só usado para montar URLs em chamadas que o dublê não intercepta
        # diretamente (buscar_email(), resposta_real() em medir_deriva.py) --
        # o conteúdo não importa, _pedir() decide a resposta pelo $filter.
        self.base = "https://graph.example/v1.0/me"
        self.chamadas: list[tuple[object, ...]] = []

    def _pedir(self, metodo: str, url: str, **kw: object) -> dict:
        self.chamadas.append(("_pedir", metodo))
        if self._resultado is not None:
            raise self._resultado
        # Deixa configurar respostas diferentes por chave (ex.: um message_id
        # ou conversation_id), procurada dentro do $filter do pedido -- usado
        # por comparar_gravado(), que faz duas procuras diferentes na mesma
        # chamada (por internetMessageId, depois por conversationId).
        filtro = str((kw.get("params") or {}).get("$filter", ""))
        for chave, resposta in self._pedir_respostas.items():
            if chave in filtro:
                return resposta
        return {"value": [{"id": "x"}]}

    def detalhe(self, msg: dict, max_body: int) -> dict:
        self.chamadas.append(("detalhe", msg["message_id"]))
        if isinstance(self._detalhe, Exception):
            raise self._detalhe
        msg.setdefault("corpo", "")
        msg.setdefault("cabecalhos", [])
        return msg

    def anexos(self, msg: dict) -> list[dict]:
        self.chamadas.append(("anexos", msg["message_id"]))
        if isinstance(self._anexos, Exception):
            raise self._anexos
        return list(self._anexos)

    def conteudo_anexo(self, msg: dict, anexo_id: str) -> bytes:
        self.chamadas.append(("conteudo_anexo", anexo_id))
        if isinstance(self._conteudo_anexo, Exception):
            raise self._conteudo_anexo
        return self._conteudo_anexo

    def historico(self, msg: dict, quantas: int, max_chars: int) -> list[dict]:
        self.chamadas.append(("historico", msg["message_id"]))
        if isinstance(self._historico, Exception):
            raise self._historico
        return list(self._historico)

    def mensagens_do_cliente(self, msg: dict, dias: int = 21) -> tuple[list[dict], bool]:
        self.chamadas.append(("mensagens_do_cliente", msg["message_id"]))
        if isinstance(self._do_cliente, Exception):
            raise self._do_cliente
        return list(self._do_cliente), self._do_cliente_completo

    def fio_irmao(self, conversation_id: str, quantas: int, max_chars: int,
                  antes_de: str) -> tuple[list[dict], set[str], bool]:
        self.chamadas.append(("fio_irmao", conversation_id))
        fio = self._fios.get(conversation_id, [])
        if isinstance(fio, Exception):
            raise fio
        antes = antes_de[:16].replace("T", " ")
        fio = [m for m in fio if m["em"] < antes]
        numeros = {n for m in fio for n in m.get("encomendas", ())}
        return list(fio), numeros, self._fios_completos.get(conversation_id, True)

    def numeros_do_fio(self, conversation_id: str, antes_de: str) -> tuple[set[str], bool]:
        """Os números do fio ATUAL inteiro, que pode ser maior do que o que
        historico() devolve (THREAD_MESSAGES). Por omissão, os do `historico`."""
        self.chamadas.append(("numeros_do_fio", conversation_id))
        if isinstance(self._numeros_fio, Exception):
            raise self._numeros_fio
        if self._numeros_fio is None:
            base = {n for m in self._historico if isinstance(self._historico, list)
                    for n in m.get("encomendas", ())}
        else:
            base = set(self._numeros_fio)
        return base, self._fio_atual_completo

    def criar_rascunho(self, message_id: str, corpo_html: str,
                       nota_html: str = "") -> str:
        # A nota vai no mesmo tuplo do corpo: é assim que os testes verificam
        # que houve UM createReply, com as duas partes lá dentro, e não dois.
        self.chamadas.append(("criar_rascunho", message_id, corpo_html, nota_html))
        if self._erro_criar_rascunho is not None:
            raise self._erro_criar_rascunho
        return self._rascunho_id

    def marcar(self, msg: dict, *categorias: str) -> None:
        # Uma entrada por categoria, para os testes antigos (que esperam
        # ("marcar", id, "Precisa de humano")) continuarem a ler-se bem quando
        # a chamada real leva também o tipo de caso e a urgência.
        for categoria in categorias:
            self.chamadas.append(("marcar", msg["message_id"], categoria))
        if self._erro_marcar is not None:
            raise self._erro_marcar

    def detalhe_rascunho(self, rascunho_id: str) -> dict | None:
        self.chamadas.append(("detalhe_rascunho", rascunho_id))
        if isinstance(self._detalhe_rascunho, Exception):
            raise self._detalhe_rascunho
        if self._detalhe_rascunho == "omisso":
            return None
        return self._detalhe_rascunho


class VerificarRestricaoDiaria(unittest.TestCase):
    """P0-2: a única defesa automática contra a política de acesso do
    Exchange ser removida. Ver Finding P0-2 em docs/07-roadmap/improvements.md.
    """

    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)

    def test_sem_outra_caixa_configurada_nao_faz_nada(self) -> None:
        c = cfg(outra_caixa_verificacao="")
        g = GraphFalso(RuntimeError("Graph 403: negado"))
        verificar_restricao_diaria(self.con, c, g)
        self.assertEqual(len(g.chamadas), 0)

    def test_403_confirma_a_restricao_e_grava_a_data(self) -> None:
        c = cfg(outra_caixa_verificacao="colega@tripat3s.com")
        g = GraphFalso(RuntimeError("Graph 403: negado"))
        verificar_restricao_diaria(self.con, c, g)
        self.assertEqual(len(g.chamadas), 1)
        self.assertEqual(ler_meta(self.con, "ultima-verificacao-seguranca"), agora()[:10])

    def test_404_nao_prova_nada_mas_nao_repete_no_mesmo_dia(self) -> None:
        c = cfg(outra_caixa_verificacao="pessoa-que-ja-saiu@tripat3s.com")
        g = GraphFalso(RuntimeError("Graph 404: não encontrado"))
        verificar_restricao_diaria(self.con, c, g)
        self.assertEqual(ler_meta(self.con, "ultima-verificacao-seguranca"), agora()[:10])

    def test_erro_diferente_nao_grava_data_tenta_outra_vez_depois(self) -> None:
        c = cfg(outra_caixa_verificacao="colega@tripat3s.com")
        g = GraphFalso(RuntimeError("Graph 500: falha do servidor"))
        verificar_restricao_diaria(self.con, c, g)
        self.assertEqual(ler_meta(self.con, "ultima-verificacao-seguranca"), "")

    def test_ja_verificado_hoje_nao_chama_o_graph_outra_vez(self) -> None:
        c = cfg(outra_caixa_verificacao="colega@tripat3s.com")
        gravar_meta(self.con, "ultima-verificacao-seguranca", agora()[:10])
        g = GraphFalso(RuntimeError("Graph 403: negado"))
        verificar_restricao_diaria(self.con, c, g)
        self.assertEqual(len(g.chamadas), 0)

    def test_sucesso_a_ler_a_outra_caixa_e_um_alarme_de_seguranca(self) -> None:
        """O cenário que a verificação existe para apanhar: a política de
        acesso deixou de restringir, e a aplicação leu uma caixa que não é a
        sua."""
        c = cfg(outra_caixa_verificacao="colega@tripat3s.com")
        g = GraphFalso(None)
        with self.assertRaises(SystemExit) as ctx:
            verificar_restricao_diaria(self.con, c, g)
        self.assertIn("ALERTA DE SEGURANÇA", str(ctx.exception))
        # De propósito, não fica gravado como "verificado" -- não seria
        # verdade, e mascararia o alarme se alguém corrigir a política e a
        # passagem seguinte relançar a verificação no mesmo dia.
        self.assertEqual(ler_meta(self.con, "ultima-verificacao-seguranca"), "")


class RegistoDeCompromissos(unittest.TestCase):
    """Sobrevive fora da janela do fio: é o problema real que resolve."""

    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)

    def test_sem_compromissos_devolve_vazio(self) -> None:
        self.assertEqual(compromissos_do_fio(self.con, "conv-1"), [])
        self.assertEqual(resumir_compromissos([]), "")

    def test_grava_e_relê(self) -> None:
        gravar_compromisso(self.con, "conv-1", "substituicao",
                           "enviar novo par de fones", "pendente", "")
        compromissos = compromissos_do_fio(self.con, "conv-1")
        self.assertEqual(len(compromissos), 1)
        self.assertEqual(compromissos[0]["tipo"], "substituicao")
        self.assertIn("enviar novo par", compromissos[0]["descricao"])

    def test_sem_data_nunca_inventa_uma(self) -> None:
        gravar_compromisso(self.con, "conv-1", "envio", "vai seguir", "pendente", "")
        c = compromissos_do_fio(self.con, "conv-1")[0]
        self.assertEqual(c["data"], "")
        self.assertIn("sem data confirmada", resumir_compromissos([c]))

    def test_atualizar_o_mesmo_tipo_substitui_nao_duplica(self) -> None:
        gravar_compromisso(self.con, "conv-1", "reembolso", "a processar",
                           "pendente", "")
        gravar_compromisso(self.con, "conv-1", "reembolso", "já emitido",
                           "concluido", "")
        compromissos = self.con.execute(
            "SELECT COUNT(*) FROM compromissos WHERE conversation_id='conv-1'"
        ).fetchone()[0]
        self.assertEqual(compromissos, 1)

    def test_concluido_nao_aparece_como_pendente(self) -> None:
        # compromissos_do_fio só devolve pendentes: um caso fechado não deve
        # continuar a aparecer como algo por cumprir.
        gravar_compromisso(self.con, "conv-1", "reembolso", "feito",
                           "concluido", "")
        self.assertEqual(compromissos_do_fio(self.con, "conv-1"), [])

    def test_conversas_diferentes_nao_se_misturam(self) -> None:
        gravar_compromisso(self.con, "conv-1", "envio", "A", "pendente", "")
        gravar_compromisso(self.con, "conv-2", "envio", "B", "pendente", "")
        self.assertEqual(len(compromissos_do_fio(self.con, "conv-1")), 1)
        self.assertEqual(compromissos_do_fio(self.con, "conv-1")[0]["descricao"], "A")

    def _envelhecer(self, dias: int, cid: str = "conv-1") -> None:
        """Recua as duas marcas, para simular um compromisso parado."""
        velho = (datetime.now(timezone.utc) - timedelta(days=dias)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        self.con.execute(
            "UPDATE compromissos SET atualizado_em = ?, criado_em = ? "
            "WHERE conversation_id = ?", (velho, velho, cid))
        self.con.commit()

    def test_idade_do_compromisso_vai_no_resumo(self) -> None:
        gravar_compromisso(self.con, "conv-1", "reembolso", "devolver 40 EUR",
                           "pendente", "")
        self._envelhecer(3)
        texto = resumir_compromissos(compromissos_do_fio(self.con, "conv-1"))
        self.assertIn("há 3 dia(s)", texto)
        self.assertNotIn("sem confirmação", texto)

    def test_compromisso_parado_deixa_de_ser_dado_como_certo(self) -> None:
        """160 de 170 nunca fecharam porque só fecham se o cliente escrever
        outra vez. Passado o limite, diz-se o que é: sem confirmação."""
        gravar_compromisso(self.con, "conv-1", "substituicao", "enviar novo par",
                           "pendente", "")
        self._envelhecer(DIAS_COMPROMISSO_SEM_CONFIRMACAO + 4)
        texto = resumir_compromissos(compromissos_do_fio(self.con, "conv-1"))
        self.assertIn("sem confirmação há 18 dias", texto)
        self.assertIn("pode já ter sido cumprido", texto)
        # Continua a aparecer: é o que dá contexto a um "e o meu reembolso?".
        self.assertIn("substituicao", texto)

    def test_email_novo_no_fio_nao_poe_a_idade_a_zero(self) -> None:
        """O bug que fazia a defesa dos 14 dias nunca disparar: o compromisso
        e regravado a cada email da mesma conversa, e o atualizado_em ia a
        zero com ele. Medido a 09/09/2026 em producao: 176 de 176 pendentes
        contavam como tendo menos de 14 dias."""
        gravar_compromisso(self.con, "conv-1", "reembolso", "devolver 40 EUR",
                           "pendente", "")
        self._envelhecer(20)
        # O cliente escreve outra vez e o modelo volta a ver a mesma promessa.
        gravar_compromisso(self.con, "conv-1", "reembolso", "devolver 40 EUR",
                           "pendente", "")
        texto = resumir_compromissos(compromissos_do_fio(self.con, "conv-1"))
        self.assertIn("sem confirmação há 20 dias", texto)

    def test_compromisso_novo_conta_a_partir_de_hoje(self) -> None:
        gravar_compromisso(self.con, "conv-1", "envio", "segue amanha",
                           "pendente", "")
        texto = resumir_compromissos(compromissos_do_fio(self.con, "conv-1"))
        self.assertIn("há 0 dia(s)", texto)

    def test_conta_quantas_vezes_o_cliente_ja_escreveu(self) -> None:
        for i in range(3):
            registar(self.con, msg(message_id=f"<{i}@x>"), "escalar", "m", "")
        self.assertEqual(emails_anteriores(self.con, "conv-1"), 3)
        self.assertEqual(emails_anteriores(self.con, "conv-outra"), 0)
        self.assertEqual(emails_anteriores(self.con, ""), 0)

    def test_repeticao_so_aparece_a_partir_da_segunda(self) -> None:
        gravar_compromisso(self.con, "conv-1", "envio", "vai seguir", "pendente", "")
        c = compromissos_do_fio(self.con, "conv-1")
        self.assertNotIn("já escreveu", resumir_compromissos(c, 1))
        self.assertIn("já escreveu 4 vezes", resumir_compromissos(c, 4))

    def test_data_ilegivel_nao_inventa_idade(self) -> None:
        gravar_compromisso(self.con, "conv-1", "envio", "vai seguir", "pendente", "")
        self.con.execute("UPDATE compromissos SET criado_em = 'lixo'")
        self.con.commit()
        self.assertEqual(dias_desde("lixo", agora()), -1)
        texto = resumir_compromissos(compromissos_do_fio(self.con, "conv-1"))
        self.assertNotIn("dia(s)", texto)

    def test_tipo_nenhum_nunca_se_grava(self) -> None:
        gravar_compromisso(self.con, "conv-1", "nenhum", "x", "pendente", "")
        self.assertEqual(compromissos_do_fio(self.con, "conv-1"), [])

    def test_conversation_id_vazio_nao_grava(self) -> None:
        gravar_compromisso(self.con, "", "envio", "x", "pendente", "")
        n = self.con.execute("SELECT COUNT(*) FROM compromissos").fetchone()[0]
        self.assertEqual(n, 0)

    def test_data_confirmada_aparece_no_resumo(self) -> None:
        gravar_compromisso(self.con, "conv-1", "envio", "duas unidades novas",
                           "pendente", "2026-08-20")
        resumo = resumir_compromissos(compromissos_do_fio(self.con, "conv-1"))
        self.assertIn("2026-08-20", resumo)



class FerramentaDeCompromissos(unittest.TestCase):
    """compromissos.py -- a lista que nenhuma pessoa tinha. A tabela era
    escrita pelo modelo e lida pelo modelo, e por isso 160 de 170 promessas
    ficaram penduradas sem ninguém poder fechá-las."""

    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)
        registar(self.con, msg(message_id="<a@x>", assunto="Encomenda #72197"),
                 "escalar", "prometido", "")
        gravar_compromisso(self.con, "conv-1", "reembolso", "devolver 40 EUR",
                           "pendente", "")

    def test_lista_o_pendente_com_assunto_e_contagem(self) -> None:
        c = pendentes(self.con)[0]
        self.assertEqual(c["tipo"], "reembolso")
        self.assertEqual(c["assunto"], "Encomenda #72197")
        self.assertEqual(c["emails"], 1)

    def test_concluido_nao_aparece_na_lista(self) -> None:
        gravar_compromisso(self.con, "conv-1", "reembolso", "feito", "concluido", "")
        self.assertEqual(pendentes(self.con), [])

    def test_filtro_por_dias_esconde_os_recentes(self) -> None:
        self.assertEqual(len(pendentes(self.con, dias_min=0)), 1)
        self.assertEqual(pendentes(self.con, dias_min=5), [])

    def test_procura_pelo_assunto_e_nao_pelo_id(self) -> None:
        """Um conversation_id tem centenas de caracteres; o que o lojista
        reconhece é o assunto."""
        self.assertEqual(procurar(self.con, "72197"), ["conv-1"])
        self.assertEqual(procurar(self.con, "conv-1"), ["conv-1"])
        self.assertEqual(procurar(self.con, "nao existe"), [])
        self.assertEqual(procurar(self.con, "  "), [])

    def test_procura_ambigua_devolve_todas(self) -> None:
        registar(self.con, msg(message_id="<b@x>", conversation_id="conv-2",
                               assunto="Encomenda #72198"), "escalar", "p", "")
        gravar_compromisso(self.con, "conv-2", "envio", "segue amanha",
                           "pendente", "")
        self.assertEqual(len(procurar(self.con, "Encomenda")), 2)

    def test_fechar_marca_cumprido_e_sai_do_contexto(self) -> None:
        self.assertEqual(fechar(self.con, "conv-1"), 1)
        self.assertEqual(pendentes(self.con), [])
        # E deixa de ser injetado no pedido ao modelo, que é o ponto todo.
        self.assertEqual(compromissos_do_fio(self.con, "conv-1"), [])

    def test_fechar_por_tipo_nao_toca_nos_outros(self) -> None:
        gravar_compromisso(self.con, "conv-1", "envio", "segue amanha",
                           "pendente", "")
        self.assertEqual(fechar(self.con, "conv-1", tipo="reembolso"), 1)
        restantes = [c["tipo"] for c in pendentes(self.con)]
        self.assertEqual(restantes, ["envio"])

    def test_fechar_o_que_ja_esta_fechado_nao_faz_nada(self) -> None:
        fechar(self.con, "conv-1")
        self.assertEqual(fechar(self.con, "conv-1"), 0)


class Anonimizacao(unittest.TestCase):
    """A anonimização do exportar.py.

    Se isto se partir, vazam dados de clientes para um ficheiro — e em silêncio,
    porque ninguém relê 200 emails à procura de um telefone que escapou.
    """

    def test_email_mantem_o_dominio(self) -> None:
        """O domínio é o que a triagem lê; sem ele os casos não testam nada."""
        self.assertEqual(
            anonimizar("escreve para ana.silva@gmail.com"),
            "escreve para <email>@gmail.com",
        )

    def test_telemovel(self) -> None:
        self.assertEqual(anonimizar("liga 912345678"), "liga <TELEFONE>")

    def test_fixo_com_espacos(self) -> None:
        """O formato em que as pessoas realmente escrevem números."""
        self.assertEqual(anonimizar("liga 21 234 5678"), "liga <TELEFONE>")

    def test_telefone_com_indicativo_e_separadores(self) -> None:
        for numero in ("+351 912 345 678", "96.123.4567", "213-456-789"):
            with self.subTest(numero=numero):
                self.assertNotIn("4", anonimizar(f"contacto {numero}"))

    def test_iban(self) -> None:
        self.assertEqual(
            anonimizar("IBAN PT50 0002 0123 1234 5678 9015 4"), "IBAN <IBAN>"
        )

    def test_codigo_postal(self) -> None:
        self.assertIn("<COD-POSTAL>", anonimizar("morada 2620-537 Ramada"))

    def test_numero_de_encomenda(self) -> None:
        self.assertEqual(
            anonimizar("a encomenda 1029384 não chegou"),
            "a encomenda <NUMERO> não chegou",
        )

    def test_nome_do_remetente_na_assinatura(self) -> None:
        limpo = anonimizar("Cumprimentos,\nAna Silva", "Ana Silva")
        self.assertNotIn("Ana", limpo)
        self.assertNotIn("Silva", limpo)

    def test_nao_troca_iniciais_curtas(self) -> None:
        """Partes com menos de 3 letras trocariam palavras por todo o lado."""
        self.assertIn("de", anonimizar("a encomenda de teste", "Ana de Sá"))

    def test_numeros_inofensivos_ficam(self) -> None:
        texto = "São 3 artigos, 25 euros, chegou dia 12"
        self.assertEqual(anonimizar(texto), texto)

    def test_nenhuma_sequencia_de_nove_digitos_sobrevive(self) -> None:
        """Rede de segurança: qualquer coisa com forma de telefone ou NIF."""
        for texto in (
            "liga 912345678", "liga 21 234 5678", "NIF 218250016",
            "+351 912 345 678", "96.123.4567",
        ):
            with self.subTest(texto=texto):
                self.assertIsNone(
                    re.search(r"(?:\d[\s.-]?){8}\d", anonimizar(texto)),
                    f"vazou um número em {texto!r}",
                )


class EnderecoAnonimizado(unittest.TestCase):
    def test_pessoa_e_tapada(self) -> None:
        self.assertEqual(anonimizar_endereco("ana.silva@gmail.com"), "<pessoa>@gmail.com")

    def test_generico_fica_intacto(self) -> None:
        """`noreply@` é categoria, não identidade: tapá-lo apagava o caso."""
        for endereco in ("noreply@shopify.com", "info@fornecedor.pt",
                         "newsletter@revista.pt"):
            with self.subTest(endereco=endereco):
                self.assertEqual(anonimizar_endereco(endereco), endereco)

    def test_endereco_sem_dominio(self) -> None:
        self.assertEqual(anonimizar_endereco("invalido"), "<endereco>")


class Palpite(unittest.TestCase):
    def test_estado_de_encomenda(self) -> None:
        for corpo in (
            "onde está a minha encomenda?",
            "ainda não chegou nada",
            "qual é o código de seguimento?",
        ):
            with self.subTest(corpo=corpo):
                self.assertEqual(palpitar("", corpo), "estado-encomenda")

    def test_devolucao(self) -> None:
        self.assertEqual(palpitar("", "quero devolver os fones"), "devolucao-garantia")

    def test_outro(self) -> None:
        self.assertEqual(palpitar("", "obrigado pelo bom serviço"), "outro")


class Processar(unittest.TestCase):
    """O caminho completo de um email -- Finding H-2. Concentra o maior
    número de ramos do sistema (10 pontos de retorno) e, até aqui, não tinha
    um único teste: nem test_assistente.py a importava, nem o eval.py a
    exercita (chama decidir() diretamente, com dados_encomenda já pronto).

    Os dublês (GraphFalso, ShopifyFalsa, ClienteFalso) já existiam para
    testar peças isoladas -- aqui ligam-se as três ao mesmo tempo, tal como
    processar() as usa a sério.
    """

    _SALTAR = {"acao": "saltar", "motivo": "não é cliente", "corpo": "", "categoria": "OUTRO"}
    _RASCUNHAR = {
        "acao": "rascunhar", "motivo": "sabia responder",
        "corpo": "Boa tarde,\n\nAs entregas demoram 24 a 48 horas.\n\nCom os melhores cumprimentos,\nA Loja",
        "categoria": "OUTRO",
    }
    _RASCUNHAR_PARCIAL = {**_RASCUNHAR, "por_responder": "pediu também um desconto por fidelidade"}
    _RASCUNHAR_CORPO_VAZIO = {"acao": "rascunhar", "motivo": "x", "corpo": "   ",
                              "categoria": "JULGAMENTO_HUMANO"}
    # Escalar traz a resposta de retenção no próprio "corpo": desde que o
    # dossiê foi removido, é uma chamada só e é este o texto que vira rascunho.
    _ESCALAR = {
        "acao": "escalar", "motivo": "pede cancelamento",
        "corpo": "Boa tarde,\n\nVamos verificar se conseguimos cancelar.",
        "categoria": "ACAO_SOBRE_ENCOMENDA",
    }
    # Sem nada seguro a dizer: o corpo fica vazio e não se cria rascunho.
    _ESCALAR_SEM_RESPOSTA = {
        "acao": "escalar", "motivo": "não está na base", "corpo": "",
        "categoria": "LACUNA_DE_CONHECIMENTO",
        "lacuna_tema": "prazo Madeira", "lacuna_em_falta": "se é diferente do continente",
    }
    _ESCALAR_URGENTE = {**_ESCALAR, "urgencia": "sim", "categoria": "JULGAMENTO_HUMANO"}
    # Caso de produção 15/09/2026 ("Troca de Inpods Pro", Marta Exemplo): o
    # modelo escala COMPROMISSO_ANTERIOR com corpo vazio sem nenhuma das 3
    # exceções do prompt se aplicar -- a rede de segurança em processar()
    # substitui isto quando confianca_encomenda é "alta"/"exata".
    _ESCALAR_COMPROMISSO_ANTERIOR_VAZIO = {
        "acao": "escalar", "motivo": "cliente pergunta se receberam a troca; só uma pessoa sabe",
        "corpo": "", "categoria": "COMPROMISSO_ANTERIOR",
    }

    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)
        self.bloqueados = BLOQUEADOS

    def _correr(self, m, c, cliente, graph=None, shopify=None):
        graph = graph if graph is not None else GraphFalso()
        shopify = shopify if shopify is not None else ShopifyFalsa()
        return processar(m, c, graph, shopify, self.con, cliente, "prompt", self.bloqueados), graph, shopify

    def _linha(self, message_id: str) -> dict:
        cols = ("message_id", "acao", "motivo", "corpo", "categoria",
                "por_responder", "lacuna_tema", "rascunho_id", "urgencia",
                "nota_interna_id", "nota_interna_texto")
        linha = self.con.execute(
            f"SELECT {', '.join(cols)} FROM processados WHERE message_id = ?", (message_id,)
        ).fetchone()
        return dict(zip(cols, linha)) if linha else {}

    # --- Antes de chegar ao modelo -------------------------------------

    def test_repetido_nao_toca_em_nada(self) -> None:
        m = msg()
        registar(self.con, m, "saltar", "já visto", "")
        resultado, graph, shopify = self._correr(m, cfg(), ClienteFalso(self._SALTAR))
        self.assertEqual(resultado, "repetido")
        self.assertEqual(graph.chamadas, [])
        self.assertEqual(shopify.chamadas, [])

    def test_saltado_pela_triagem_nunca_chega_ao_detalhe(self) -> None:
        m = msg(de="newsletter@algumaloja.com")
        resultado, graph, _ = self._correr(m, cfg(), ClienteFalso(self._SALTAR))
        self.assertEqual(resultado, "saltado")
        self.assertEqual(graph.chamadas, [])  # nunca chegou a pedir detalhe()
        self.assertEqual(self._linha(m["message_id"])["motivo"], "remetente-automatico:newsletter")

    def test_mensagem_apagada_a_meio_e_saltada_sem_derrubar(self) -> None:
        """O bug de produção de 26/08/2026 (ver Finding C-1 / cursor_seguro):
        o Graph devolve 404 ao pedir o detalhe porque a mensagem já não está
        lá. Salta-se só esta, sem propagar a exceção."""
        m = msg()
        graph = GraphFalso(detalhe=RuntimeError("Graph 404: ErrorItemNotFound"))
        resultado, _, _ = self._correr(m, cfg(), ClienteFalso(self._SALTAR), graph=graph)
        self.assertEqual(resultado, "saltado")
        self.assertEqual(self._linha(m["message_id"])["motivo"],
                          "mensagem-desapareceu-antes-do-detalhe")

    def test_erro_no_detalhe_que_nao_e_404_propaga(self) -> None:
        """Só o 404 tem tratamento especial. Um 500 (ou qualquer outro) tem
        de continuar a propagar -- é um erro genuíno, não "a mensagem já não
        está lá"."""
        m = msg()
        graph = GraphFalso(detalhe=RuntimeError("Graph 500: falha do servidor"))
        with self.assertRaises(RuntimeError):
            self._correr(m, cfg(), ClienteFalso(self._SALTAR), graph=graph)

    def test_formulario_de_contacto_nao_reconhecido_e_saltado(self) -> None:
        m = msg(
            de="mailer@shopify.com", nome="tripat3s (Shopify)",
            assunto="Nova mensagem de cliente da loja",
            corpo="Aviso qualquer da plataforma, não é o formulário.",
        )
        resultado, _, _ = self._correr(m, cfg(), ClienteFalso(self._SALTAR))
        self.assertEqual(resultado, "saltado")
        self.assertEqual(self._linha(m["message_id"])["motivo"],
                          "formulario-contacto-nao-reconhecido")

    def test_saltado_pelos_cabecalhos_depois_do_detalhe(self) -> None:
        """Diferente da triagem inicial: só se decide depois de ir buscar o
        detalhe (cabeçalhos não vêm na listagem)."""
        m = msg(cabecalhos=[("Precedence", "bulk")])
        resultado, graph, _ = self._correr(m, cfg(), ClienteFalso(self._SALTAR))
        self.assertEqual(resultado, "saltado")
        self.assertEqual(len(graph.chamadas), 1)  # chegou a pedir detalhe()
        self.assertEqual(self._linha(m["message_id"])["motivo"], "precedence-massa")

    # --- Anexos e histórico: falhas isoladas não impedem a decisão ------

    def test_erro_a_ir_buscar_anexos_nao_impede_a_decisao(self) -> None:
        m = msg(tem_anexos=True)
        graph = GraphFalso(anexos=RuntimeError("Graph 500"))
        resultado, _, _ = self._correr(m, cfg(), ClienteFalso(self._SALTAR), graph=graph)
        self.assertEqual(resultado, "saltado")  # decidiu na mesma, sem imagem nenhuma

    def test_anexo_de_imagem_valido_chega_ao_pedido_do_modelo(self) -> None:
        m = msg(tem_anexos=True)
        graph = GraphFalso(
            anexos=[{
                "id": "a1", "contentType": "image/png", "size": 100,
                "@odata.type": "#microsoft.graph.fileAttachment", "isInline": False,
            }],
            conteudo_anexo=b"bytes-da-imagem",
        )
        cliente = ClienteFalso(self._SALTAR)
        self._correr(m, cfg(), cliente, graph=graph)
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIsInstance(conteudo, list)
        self.assertEqual(conteudo[1]["type"], "image")

    def test_erro_a_ir_buscar_historico_nao_impede_a_decisao(self) -> None:
        m = msg(conversation_id="conv-1")
        graph = GraphFalso(historico=RuntimeError("Graph 500"))
        resultado, _, _ = self._correr(m, cfg(), ClienteFalso(self._SALTAR), graph=graph)
        self.assertEqual(resultado, "saltado")

    def test_historico_do_fio_chega_ao_pedido_do_modelo(self) -> None:
        m = msg(conversation_id="conv-1")
        graph = GraphFalso(historico=[
            {"de": "cliente@gmail.com", "em": "2026-08-01 10:00", "texto": "sabe quando envia?"},
        ])
        cliente = ClienteFalso(self._SALTAR)
        self._correr(m, cfg(), cliente, graph=graph)
        self.assertIn("sabe quando envia?", cliente.pedidos[0]["messages"][0]["content"])

    def test_compromisso_registado_chega_ao_pedido_do_modelo(self) -> None:
        gravar_compromisso(self.con, "conv-1", "reembolso", "39,90€ prometidos", "pendente", "")
        m = msg(conversation_id="conv-1")
        cliente = ClienteFalso(self._SALTAR)
        self._correr(m, cfg(registo_compromissos=True), cliente)
        self.assertIn("39,90€ prometidos", cliente.pedidos[0]["messages"][0]["content"])

    # --- Identidade e dados da encomenda ---------------------------------

    def test_modo_compatibilidade_encontra_por_numero_mais_email(self) -> None:
        m = msg(corpo="Boa tarde, a encomenda 71910 ainda não chegou.")
        shopify = ShopifyFalsa(por_numero=[encomenda_falsa(name="#71910", email="cliente@gmail.com")])
        cliente = ClienteFalso(self._SALTAR)
        self._correr(m, cfg(resolver_identidade=False), cliente, shopify=shopify)
        self.assertIn("#71910", cliente.pedidos[0]["messages"][0]["content"])

    def test_resolucao_por_niveis_dados_chegam_ao_pedido(self) -> None:
        m = msg(corpo="Boa tarde, a encomenda 71910 ainda não chegou.")
        shopify = ShopifyFalsa(por_numero=[encomenda_falsa(name="#71910", email="cliente@gmail.com")])
        cliente = ClienteFalso(self._SALTAR)
        self._correr(m, cfg(resolver_identidade=True), cliente, shopify=shopify)
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIn("#71910", conteudo)
        self.assertIn("Dados da encomenda", conteudo)

    # --- Sinais verificados pelo sistema (feedback do lojista, 24-29/09) --

    def _pedido(self, m, encomenda=None, graph=None, shopify=None, **cfg_over) -> str:
        cliente = ClienteFalso(self._SALTAR)
        if shopify is None:
            shopify = ShopifyFalsa(por_numero=[encomenda] if encomenda else [])
        self._correr(m, cfg(**cfg_over), cliente, graph=graph, shopify=shopify)
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        return conteudo if isinstance(conteudo, str) else conteudo[0]["text"]

    _COM_RASTREIO = {
        "fulfillment_status": "fulfilled",
        "fulfillments": [{"id": 1, "tracking_number": "RR123456789PT",
                          "tracking_company": "CTT", "shipment_status": "in_transit"}],
    }

    def test_cliente_que_nao_rastreia_nao_recebe_o_codigo_no_pedido(self) -> None:
        """Caso #73028: o assistente colou código e transportadora a quem
        dizia não conseguir rastrear."""
        m = msg(corpo="Encomenda 71910: não consigo rastrear, já passaram 48h.")
        pedido = self._pedido(m, encomenda_falsa(**self._COM_RASTREIO))
        self.assertNotIn("RR123456789PT", pedido)
        self.assertNotIn("CTT", pedido)
        self.assertIn("Sinais verificados pelo sistema", pedido)
        self.assertIn("vão analisar já o que se passa", pedido)

    def test_pergunta_normal_de_rastreio_continua_a_receber_o_codigo(self) -> None:
        m = msg(corpo="Encomenda 71910: já foi enviada?")
        pedido = self._pedido(m, encomenda_falsa(**self._COM_RASTREIO))
        self.assertIn("RR123456789PT", pedido)
        self.assertNotIn("Sinais verificados pelo sistema", pedido)

    def test_alteracao_de_ponto_sem_rastreio_e_possivel(self) -> None:
        m = msg(corpo="Encomenda 71910: conseguem alterar o ponto de recolha?")
        pedido = self._pedido(m, encomenda_falsa(fulfillment_status=None, fulfillments=[]))
        self.assertIn("vão tentar alterar e fazer os possíveis", pedido)

    def test_alteracao_de_ponto_com_rastreio_nao_garante(self) -> None:
        m = msg(corpo="Encomenda 71910: conseguem alterar o ponto de recolha?")
        pedido = self._pedido(m, encomenda_falsa(**self._COM_RASTREIO))
        self.assertIn("Não garantas", pedido)
        self.assertNotIn("vão tentar alterar e fazer os possíveis", pedido)

    def test_alteracao_com_shopify_em_baixo_nao_diz_nada(self) -> None:
        m = msg(corpo="Encomenda 71910: conseguem alterar o ponto de recolha?")
        pedido = self._pedido(m, shopify=ShopifyFalsa(rebenta=True))
        self.assertNotIn("Sinais verificados pelo sistema", pedido)

    def test_alteracao_com_identidade_nao_provada_nao_diz_nada(self) -> None:
        """Existe uma encomenda com esse número mas é de outra pessoa: nada
        sobre ela chega ao modelo, sinais incluídos."""
        m = msg(corpo="Encomenda 71910: conseguem alterar o ponto de recolha?")
        pedido = self._pedido(m, encomenda_falsa(email="dona@gmail.com"))
        self.assertNotIn("podes dizer", pedido)
        self.assertNotIn("Não garantas", pedido)

    def test_alteracao_com_duas_encomendas_nao_diz_nada(self) -> None:
        m = msg(corpo="Encomenda #71910 e #71911: conseguem alterar o ponto de recolha?")
        shopify = ShopifyFalsa(por_numero=[encomenda_falsa(name="#71910"),
                                           encomenda_falsa(name="#71911")])
        pedido = self._pedido(m, shopify=shopify)
        self.assertIn("mais do que uma encomenda", pedido)  # chegou ao ramo dos dados
        self.assertNotIn("podes dizer", pedido)
        self.assertNotIn("Não garantas", pedido)

    def test_repeticao_sem_compromissos_chega_ao_pedido(self) -> None:
        for i in (1, 2):
            registar(self.con, msg(message_id=f"<antes{i}@x>"), "saltar", "x", "")
        pedido = self._pedido(msg(corpo="Alguma novidade?"))
        self.assertIn("já escreveu 2 vezes", pedido)

    def test_primeira_repeticao_nao_gasta_uma_linha(self) -> None:
        registar(self.con, msg(message_id="<antes1@x>"), "saltar", "x", "")
        pedido = self._pedido(msg(corpo="Alguma novidade?"))
        self.assertNotIn("já escreveu", pedido)

    def test_repeticao_com_compromissos_aparece_uma_vez_so(self) -> None:
        for i in (1, 2, 3):
            registar(self.con, msg(message_id=f"<antes{i}@x>"), "saltar", "x", "")
        gravar_compromisso(self.con, "conv-1", "envio", "vai seguir", "pendente", "")
        pedido = self._pedido(msg(corpo="Alguma novidade?"))
        self.assertEqual(pedido.count("já escreveu"), 1)

    def test_anexo_vazio_chega_ao_pedido_como_vazio(self) -> None:
        """Caso do IBAN: o rascunho confirmou a receção só pelo texto."""
        graph = GraphFalso(anexos=[{
            "id": "a1", "name": "iban.pdf", "contentType": "application/pdf", "size": 0,
            "@odata.type": "#microsoft.graph.fileAttachment", "isInline": False,
        }])
        m = msg(tem_anexos=True, corpo="Envio o IBAN em anexo para o reembolso")
        pedido = self._pedido(m, graph=graph)
        self.assertIn("VAZIO", pedido)
        self.assertNotIn("não chegou nenhum anexo", pedido)

    def test_diz_que_anexou_mas_nao_ha_anexo(self) -> None:
        m = msg(tem_anexos=False, corpo="Envio o IBAN em anexo para o reembolso")
        self.assertIn("não chegou nenhum anexo", self._pedido(m))

    def test_so_anexos_inline_contam_como_nenhum(self) -> None:
        """A imagem da assinatura não é o ficheiro que o cliente diz ter enviado."""
        graph = GraphFalso(anexos=[{
            "id": "a1", "name": "logo.png", "contentType": "image/png", "size": 4000,
            "@odata.type": "#microsoft.graph.fileAttachment", "isInline": True,
        }])
        m = msg(tem_anexos=True, corpo="Envio o IBAN em anexo")
        self.assertIn("não chegou nenhum anexo", self._pedido(m, graph=graph))

    def test_anexo_real_com_promessa_de_anexo_nao_leva_a_nota_de_falta(self) -> None:
        graph = GraphFalso(anexos=[{
            "id": "a1", "name": "foto.png", "contentType": "image/png", "size": 100,
            "@odata.type": "#microsoft.graph.fileAttachment", "isInline": False,
        }], conteudo_anexo=b"bytes")
        m = msg(tem_anexos=True, corpo="Seguem as fotos em anexo")
        self.assertNotIn("não chegou nenhum anexo", self._pedido(m, graph=graph))

    def test_anexos_nao_inspecionados_nao_provam_que_faltam(self) -> None:
        """Falha a listar, ou processamento de imagens desligado: não se sabe
        se o anexo existe, por isso não se diz que não chegou."""
        m = msg(tem_anexos=True, corpo="Envio o IBAN em anexo")
        com_erro = self._pedido(m, graph=GraphFalso(anexos=RuntimeError("Graph 500")))
        self.assertNotIn("não chegou nenhum anexo", com_erro)
        m2 = msg(tem_anexos=True, corpo="Envio o IBAN em anexo", message_id="<outro@x>")
        desligado = self._pedido(m2, processar_imagens=False)
        self.assertNotIn("não chegou nenhum anexo", desligado)

    # --- Fios-irmãos: o caso da Marta Exemplo (30/09/2026) ------------------

    @staticmethod
    def _f(em: str, de: str, texto: str, encomendas: tuple = ()) -> dict:
        return {"de": de, "em": em, "texto": texto, "encomendas": list(encomendas),
                "tem_anexos": False}

    _UMA_COMPRA = [{"name": "#71742", "email": "cliente@gmail.com", "fulfillments": [],
                    "fulfillment_status": None, "financial_status": "paid",
                    "created_at": "2026-08-10T10:00:00Z",
                    "customer": {"first_name": "Marta", "last_name": "Alves", "phone": None},
                    "shipping_address": {"zip": "2620-537", "phone": None}}]

    def _marta(self, corpo: str = "Sobre a encomenda 71742: não estou a perceber o combinado.",
               assunto_irma: str = "Inpods Pro 2 sem funcionar",
               irma_em: str = "2026-09-21T08:02:00Z", atuais: int = 2,
               texto_irma: str = "Vamos enviar-lhe gratuitamente um artigo adicional.",
               numeros_irma: tuple = ("71742",), **graph_extra):
        m = msg(conversation_id="conv-atual", assunto="Re: Inpods Pro 2 sem funcionar",
                recebido="2026-09-23T18:25:00Z", corpo=corpo)
        fio_atual = [self._f(f"2026-09-22 {10 + i:02d}:00",
                             "cliente@gmail.com" if i % 2 == 0 else CAIXA, f"mensagem atual {i}")
                     for i in range(atuais)]
        irma = {"conversation_id": "conv-irma", "assunto": assunto_irma,
                "de": "cliente@gmail.com", "recebido": irma_em}
        graph = GraphFalso(
            historico=fio_atual, do_cliente=[irma],
            fios={"conv-irma": [self._f("2026-09-21 07:35", CAIXA, texto_irma, numeros_irma)]},
            **graph_extra)
        return m, graph

    def _irma(self, m, graph, compras=None, **cfg_over) -> str:
        """O pedido ao modelo com os fios-irmãos ligados. Por omissão o cliente
        tem uma única compra, como a Marta (nenhum dos lados diz número)."""
        compras = self._UMA_COMPRA if compras is None else compras
        shopify = ShopifyFalsa(por_email=compras, por_numero=compras)
        return self._pedido(m, graph=graph, shopify=shopify, fios_irmaos=True, **cfg_over)

    def test_marta_com_o_mesmo_numero_nos_dois_fios_o_acordo_chega_ao_modelo(self) -> None:
        """O caso real, com o identificador que lhe faltava: a oferta de 21/09
        numa conversa irmã que o email de 23/09 não continha, e as duas
        dizem a encomenda 71742."""
        m, graph = self._marta()
        gravar_compromisso(self.con, "conv-irma", "outro",
                           "artigo adicional gratuito na próxima encomenda", "pendente", "")
        pedido = self._irma(m, graph)
        self.assertIn("(fio anterior): Vamos enviar-lhe gratuitamente um artigo adicional", pedido)
        self.assertIn("numa conversa anterior do mesmo caso", pedido)
        self.assertIn("artigo adicional gratuito na próxima encomenda", pedido)

    def test_marta_real_sem_numero_em_nenhum_fio_nao_liga(self) -> None:
        """Como o caso aconteceu de facto: nenhum dos fios cita a encomenda, e
        a Shopify só vê uma compra. Não há identificador seguro, por isso não
        se liga -- mesmo sendo, neste caso, o mesmo caso."""
        m, graph = self._marta(corpo="Não estou a perceber o combinado.", numeros_irma=())
        gravar_compromisso(self.con, "conv-irma", "outro", "artigo adicional gratuito",
                           "pendente", "")
        pedido = self._irma(m, graph)   # a Shopify devolve uma única compra
        self.assertNotIn("fio anterior", pedido)
        self.assertNotIn("artigo adicional", pedido)
        self.assertNotIn("Compromissos já registados", pedido)
        self.assertNotIn(("mensagens_do_cliente", m["message_id"]), graph.chamadas)

    def test_compra_unica_visivel_com_encomenda_antiga_fora_da_vista_nao_liga(self) -> None:
        """A Shopify mostra só a compra recente; a antiga não aparece. Dois
        fios sem número, um de cada compra: nada os pode ligar."""
        recente = [{**self._UMA_COMPRA[0], "name": "#73111", "created_at": "2026-09-15T10:00:00Z"}]
        m, graph = self._marta(corpo="Não estou a perceber o combinado.", numeros_irma=(),
                               texto_irma="Sobre a compra antiga: vamos enviar um artigo.")
        gravar_compromisso(self.con, "conv-irma", "envio", "envio da compra antiga",
                           "pendente", "")
        pedido = self._irma(m, graph, compras=recente)
        self.assertNotIn("fio anterior", pedido)
        self.assertNotIn("envio da compra antiga", pedido)

    def test_sem_identificador_seguro_o_pedido_e_o_de_antes_dos_fios_irmaos(self) -> None:
        def sem_hora(p: str) -> str:
            return "\n".join(l for l in p.split("\n") if not l.startswith("Data e hora"))

        m, graph = self._marta(corpo="Não estou a perceber o combinado.", numeros_irma=())
        m2, graph2 = self._marta(corpo="Não estou a perceber o combinado.", numeros_irma=())
        m2["message_id"] = "<segunda@x>"
        self.assertEqual(
            sem_hora(self._irma(m, graph)),
            sem_hora(self._pedido(m2, graph=graph2, fios_irmaos=False,
                                  shopify=ShopifyFalsa(por_email=self._UMA_COMPRA))))

    def test_sem_numero_e_com_varias_compras_nao_liga(self) -> None:
        m, graph = self._marta(corpo="Não estou a perceber o combinado.", numeros_irma=())
        gravar_compromisso(self.con, "conv-irma", "outro", "oferta da outra compra", "pendente", "")
        duas = [{**self._UMA_COMPRA[0]}, {**self._UMA_COMPRA[0], "name": "#71999"}]
        pedido = self._irma(m, graph, compras=duas)
        self.assertNotIn("fio anterior", pedido)
        self.assertNotIn("oferta da outra compra", pedido)

    # --- O fio atual lido inteiro para decidir (limite de THREAD_MESSAGES) --

    def test_numero_que_o_corte_deixou_de_fora_do_fio_atual_impede_a_ligacao(self) -> None:
        """Fio atual com 9 mensagens: a mais antiga diz #73000, a recente
        #73111, e o THREAD_MESSAGES só deixa passar as 8 últimas. O matching
        vê {73000, 73111} e a irmã de {73111} não liga."""
        m, graph = self._marta(corpo="Sobre a encomenda 73111: não percebo o combinado.",
                               numeros_irma=("73111",), atuais=8,
                               numeros_fio={"73000", "73111"})
        gravar_compromisso(self.con, "conv-irma", "envio", "envio da 73111", "pendente", "")
        pedido = self._irma(m, graph)
        self.assertEqual(len(self._linhas_do_fio(pedido)), 8)  # o modelo continua com 8
        self.assertNotIn("fio anterior", pedido)
        self.assertNotIn("envio da 73111", pedido)

    def test_fio_atual_completo_com_um_so_numero_liga(self) -> None:
        m, graph = self._marta(corpo="Sobre a encomenda 73111: não percebo o combinado.",
                               numeros_irma=("73111",), numeros_fio={"73111"})
        self.assertIn("fio anterior", self._irma(m, graph))

    def test_fio_atual_que_nao_coube_nas_paginas_nao_liga(self) -> None:
        m, graph = self._marta(fio_atual_completo=False)
        pedido = self._irma(m, graph)
        self.assertNotIn("fio anterior", pedido)
        self.assertNotIn("mensagens_do_cliente", [c[0] for c in graph.chamadas])
        self.assertIn("mensagem atual 0", pedido)

    def test_falha_a_ler_o_fio_atual_continua_sem_irmas(self) -> None:
        m, graph = self._marta(numeros_fio=RuntimeError("Graph 500 ao ler o fio atual"))
        pedido = self._irma(m, graph)
        self.assertNotIn("fio anterior", pedido)
        self.assertIn("mensagem atual 0", pedido)

    def test_numero_em_comum_liga_mesmo_com_varias_compras(self) -> None:
        m, graph = self._marta(corpo="Sobre a encomenda 73111: não percebo o combinado.",
                               numeros_irma=("73111",))
        duas = [{**self._UMA_COMPRA[0], "name": "#73111"}, {**self._UMA_COMPRA[0], "name": "#73000"}]
        pedido = self._irma(m, graph, compras=duas)
        self.assertIn("fio anterior", pedido)

    def test_irma_com_duas_encomendas_nao_liga_e_o_compromisso_da_outra_nao_entra(self) -> None:
        m, graph = self._marta(corpo="Sobre a encomenda 73111: não percebo o combinado.",
                               texto_irma="Reembolso da 73000 e envio da 73111.",
                               numeros_irma=("73111", "73000"))
        gravar_compromisso(self.con, "conv-irma", "reembolso", "reembolso da 73000",
                           "pendente", "")
        pedido = self._irma(m, graph)
        self.assertNotIn("73000", pedido)
        self.assertNotIn("Compromissos já registados", pedido)

    def test_irma_so_da_mesma_encomenda_liga_e_o_compromisso_entra(self) -> None:
        m, graph = self._marta(corpo="Sobre a encomenda 73111: não percebo o combinado.",
                               numeros_irma=("73111",))
        gravar_compromisso(self.con, "conv-irma", "envio", "envio da 73111", "pendente", "")
        pedido = self._irma(m, graph)
        self.assertIn("envio da 73111", pedido)
        self.assertIn("fio anterior", pedido)

    def test_mesmo_cliente_outra_encomenda_nao_mistura_contexto_nem_compromisso(self) -> None:
        m, graph = self._marta(corpo="Sobre a encomenda 73111, não percebo o combinado.",
                               texto_irma="Reembolso da encomenda 73000 até sexta.",
                               numeros_irma=("73000",))
        gravar_compromisso(self.con, "conv-irma", "reembolso",
                           "reembolso da 73000", "pendente", "")
        pedido = self._irma(m, graph)
        self.assertNotIn("73000", pedido)
        self.assertNotIn("fio anterior", pedido)
        self.assertNotIn("Compromissos já registados", pedido)

    def test_assunto_parecido_de_outro_caso_nao_mistura(self) -> None:
        m, graph = self._marta(assunto_irma="Inpods Pro 4 sem funcionar")
        gravar_compromisso(self.con, "conv-irma", "outro", "oferta do Pro 4", "pendente", "")
        pedido = self._irma(m, graph)
        self.assertNotIn("artigo adicional", pedido)
        self.assertNotIn("oferta do Pro 4", pedido)

    def test_irma_com_mais_de_21_dias_fica_de_fora(self) -> None:
        m, graph = self._marta(irma_em="2026-08-25T10:00:00Z")
        gravar_compromisso(self.con, "conv-irma", "outro", "oferta antiga", "pendente", "")
        pedido = self._irma(m, graph)
        self.assertNotIn("artigo adicional", pedido)
        self.assertNotIn("oferta antiga", pedido)
        self.assertNotIn(("fio_irmao", "conv-irma"), graph.chamadas)

    @staticmethod
    def _linhas_do_fio(pedido: str) -> list[str]:
        bloco = pedido.split("Conversa anterior neste fio:\n", 1)[1].split("\n\nEmail novo", 1)[0]
        return bloco.split("\n")

    def test_a_irma_nao_aumenta_o_fio_que_vai_ao_modelo(self) -> None:
        m, graph = self._marta(atuais=8)
        com = self._linhas_do_fio(self._irma(m, graph))
        m2, graph2 = self._marta(atuais=8)
        m2["message_id"] = "<segunda@x>"
        sem = self._linhas_do_fio(self._pedido(m2, graph=graph2))
        self.assertEqual(len(sem), 8)
        self.assertEqual(len(com), 8)
        self.assertEqual(sum("(fio anterior)" in l for l in com), 1)
        self.assertEqual([l for l in com if "fio anterior" not in l], sem[1:])

    def test_sem_irma_o_pedido_e_igual_ao_de_antes(self) -> None:
        def sem_hora(p: str) -> str:
            return "\n".join(l for l in p.split("\n") if not l.startswith("Data e hora"))

        m, graph = self._marta()
        graph._do_cliente = []
        m2, graph2 = self._marta()
        m2["message_id"] = "<segunda@x>"
        graph2._do_cliente = []
        antes = self._pedido(m2, graph=graph2, fios_irmaos=False,
                             shopify=ShopifyFalsa(por_email=self._UMA_COMPRA,
                                                  por_numero=self._UMA_COMPRA))
        self.assertEqual(sem_hora(self._irma(m, graph)), sem_hora(antes))

    def test_por_omissao_esta_desligado_e_nem_consulta_o_graph(self) -> None:
        self.assertFalse(cfg().fios_irmaos)
        m, graph = self._marta()
        pedido = self._pedido(m, graph=graph,
                              shopify=ShopifyFalsa(por_email=self._UMA_COMPRA))
        self.assertNotIn("fio anterior", pedido)
        self.assertNotIn("mensagens_do_cliente", [c[0] for c in graph.chamadas])

    def test_falha_a_procurar_irmas_deixa_o_fio_como_estava(self) -> None:
        m, graph = self._marta()
        graph._do_cliente = RuntimeError("Graph 500")
        pedido = self._irma(m, graph)
        self.assertIn("mensagem atual 0", pedido)
        self.assertNotIn("fio anterior", pedido)

    def test_falha_a_ler_o_fio_da_irma_deixa_o_fio_como_estava(self) -> None:
        """Graph falha na página seguinte do fio da irmã: fail-closed, e o
        email é tratado na mesma com a conversa atual."""
        m, graph = self._marta()
        graph._fios["conv-irma"] = RuntimeError("Graph 500 na página 2")
        pedido = self._irma(m, graph)
        self.assertIn("mensagem atual 0", pedido)
        self.assertNotIn("fio anterior", pedido)

    def test_lista_do_cliente_incompleta_nao_liga(self) -> None:
        m, graph = self._marta(do_cliente_completo=False)
        pedido = self._irma(m, graph)
        self.assertNotIn("fio anterior", pedido)
        self.assertNotIn(("fio_irmao", "conv-irma"), graph.chamadas)

    def test_fio_da_irma_incompleto_nao_liga_e_o_email_e_tratado(self) -> None:
        m, graph = self._marta(fios_completos={"conv-irma": False})
        gravar_compromisso(self.con, "conv-irma", "outro", "oferta incompleta", "pendente", "")
        pedido = self._irma(m, graph)
        self.assertNotIn("fio anterior", pedido)
        self.assertNotIn("oferta incompleta", pedido)
        self.assertIn("mensagem atual 0", pedido)

    def test_o_numero_da_encomenda_nunca_vem_da_conversa_irma(self) -> None:
        """A irmã fala da 71910 e o email atual não diz número nenhum: a
        encomenda a consultar não pode passar a ser a da irmã."""
        m, graph = self._marta(texto_irma="Sobre a encomenda 71910 vamos enviar um artigo.",
                               numeros_irma=("71910",))
        shopify = ShopifyFalsa(por_email=self._UMA_COMPRA,
                               por_numero=[encomenda_falsa(name="#71910")])
        self._pedido(m, graph=graph, shopify=shopify, fios_irmaos=True)
        self.assertNotIn(("numero", "71910"), shopify.chamadas)

    def test_erro_na_shopify_nao_impede_a_decisao(self) -> None:
        m = msg(corpo="Encomenda 71910, ainda não chegou.")
        shopify = ShopifyFalsa(rebenta=True)
        resultado, _, _ = self._correr(m, cfg(), ClienteFalso(self._SALTAR), shopify=shopify)
        self.assertEqual(resultado, "saltado")  # decidiu na mesma, sem dados

    def test_confianca_media_avisa_sem_revelar_dados(self) -> None:
        """Existe encomenda com o número, mas o email não bate certo e não há
        outro indício -- não se revela nada, só se avisa."""
        m = msg(de="curioso@gmail.com", corpo="Encomenda 71910, qual o estado?")
        shopify = ShopifyFalsa(por_numero=[encomenda_falsa(name="#71910", email="dona@gmail.com")])
        cliente = ClienteFalso(self._SALTAR)
        self._correr(m, cfg(), cliente, shopify=shopify)
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIn("não foi possível confirmar", conteudo)
        self.assertIn("IDENTIDADE_NAO_VERIFICADA", conteudo)
        self.assertNotIn("2026-08-10", conteudo)  # created_at da encomenda_falsa -- não vaza

    def test_numero_sem_correspondencia_avisa_dados_em_falta(self) -> None:
        m = msg(corpo="Encomenda 30402, ainda não chegou.")
        cliente = ClienteFalso(self._SALTAR)
        self._correr(m, cfg(), cliente, shopify=ShopifyFalsa(por_numero=[]))
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIn("DADOS_ENCOMENDA_EM_FALTA", conteudo)

    def test_numero_sem_correspondencia_nao_bloqueia_o_resto_do_email(self) -> None:
        """O aviso delimita o que escala, em vez de condenar o email inteiro.

        Caso real de 16/09/2026 (Ana Exemplo, "Garantia", encomenda #69043 de
        07/04/2026): a Shopify só devolve os últimos 60 dias sem
        `read_all_orders`, a consulta veio vazia, e o aviso -- que dizia só
        "Categoria: DADOS_ENCOMENDA_EM_FALTA" -- levou a escalar com o corpo
        vazio um pedido de garantia cujo primeiro passo (prova e testes) a base
        de conhecimento cobre sem precisar da encomenda. O cliente ficou sem
        resposta nenhuma.

        Duas coisas a garantir aqui, ambas sobre o texto que chega ao modelo:
        que o aviso não infere uma causa que ninguém verificou (nem "a consulta
        falhou", nem "a encomenda não é desta pessoa"), e que diz explicitamente
        que só escala o que depende dos dados da encomenda.
        """
        m = msg(corpo="Encomenda 30402, ainda não chegou.")
        cliente = ClienteFalso(self._SALTAR)
        self._correr(m, cfg(), cliente, shopify=ShopifyFalsa(por_numero=[]))
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIn("depender de dados específicos dessa encomenda", conteudo)
        self.assertIn("por_responder", conteudo)
        # A causa não é conhecida: o aviso não pode afirmar nenhuma das duas
        # que estavam aqui antes.
        self.assertNotIn("a consulta falhou", conteudo)
        self.assertNotIn("não pertence a quem escreveu", conteudo)

    def test_varias_encomendas_do_mesmo_email_pede_para_especificar_sem_escalar(self) -> None:
        """Diferente de 'media' ou de um número sem correspondência: aqui o
        email de quem escreveu bate com as duas encomendas -- a identidade
        já está provada, só falta saber qual delas. Não é suposto forçar
        IDENTIDADE_NAO_VERIFICADA nem esconder o número e a data, que já não
        são segredo (ver Correspondencia.opcoes)."""
        m = msg(de="cliente@gmail.com", corpo="Encomenda 71910, qual o estado?")
        shopify = ShopifyFalsa(por_numero=[
            encomenda_falsa(name="#71910", email="cliente@gmail.com"),
            encomenda_falsa(name="#71910", email="cliente@gmail.com",
                             created_at="2026-08-20T10:00:00Z"),
        ])
        cliente = ClienteFalso(self._SALTAR)
        self._correr(m, cfg(), cliente, shopify=shopify)
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertNotIn("IDENTIDADE_NAO_VERIFICADA", conteudo)
        self.assertIn("#71910 (2026-08-10)", conteudo)
        self.assertIn("#71910 (2026-08-20)", conteudo)
        self.assertIn("perguntando a qual das encomendas", conteudo)
        # A garantia de segurança que continua a valer: nenhum outro dado
        # da encomenda (o nome da cliente é "Marta Pinho" na fixture).
        self.assertNotIn("Marta", conteudo)
        self.assertNotIn("2620-537", conteudo)

    def test_numero_com_varios_candidatos_sem_email_a_bater_continua_a_escalar(self) -> None:
        """O caso genuinamente inseguro: o número existe em mais do que uma
        encomenda e nenhuma tem o email de quem escreveu -- aqui não há
        titularidade provada nenhuma, e o tratamento continua a ser o
        silêncio total, sem opções."""
        m = msg(de="curioso@gmail.com", corpo="Encomenda 71910, qual o estado?")
        shopify = ShopifyFalsa(por_numero=[
            encomenda_falsa(name="#71910", email="outra-pessoa@gmail.com"),
            encomenda_falsa(name="#71910", email="mais-outra@gmail.com"),
        ])
        cliente = ClienteFalso(self._SALTAR)
        self._correr(m, cfg(), cliente, shopify=shopify)
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIn("IDENTIDADE_NAO_VERIFICADA", conteudo)
        self.assertIn("2 encomendas possíveis", conteudo)
        self.assertNotIn("2026-08-10", conteudo)

    # --- Aplicação da decisão: rascunhar ---------------------------------

    def test_rascunhar_em_dry_run_nao_chama_o_graph_para_escrever(self) -> None:
        m = msg()
        resultado, graph, _ = self._correr(m, cfg(dry_run=True), ClienteFalso(self._RASCUNHAR))
        self.assertEqual(resultado, "rascunhado")
        self.assertNotIn("criar_rascunho", [c[0] for c in graph.chamadas])
        self.assertNotIn("marcar", [c[0] for c in graph.chamadas])
        self.assertEqual(self._linha(m["message_id"])["acao"], "rascunhar")

    def test_rascunhar_fora_de_dry_run_cria_rascunho_e_marca(self) -> None:
        m = msg()
        resultado, graph, _ = self._correr(m, cfg(dry_run=False), ClienteFalso(self._RASCUNHAR))
        self.assertEqual(resultado, "rascunhado")
        nomes = [c[0] for c in graph.chamadas]
        self.assertEqual(nomes.count("criar_rascunho"), 1)
        self.assertEqual([c for c in graph.chamadas if c[0] == "marcar"],
                          [("marcar", m["message_id"], "IA-Rascunhado")])
        self.assertEqual(self._linha(m["message_id"])["rascunho_id"], "AAMk-fake")

    def test_erro_a_criar_rascunho_nao_derruba_a_passagem(self) -> None:
        """Bug encontrado ao ligar o rascunho_id ao registo: sem try/except
        aqui, uma falha do Graph nesta chamada propagava por processar() e
        main() acima, derrubando a passagem inteira -- não só este email, mas
        todos os que viriam a seguir no mesmo lote."""
        m = msg()
        graph = GraphFalso(criar_rascunho=RuntimeError("Graph 500: instável"))
        resultado, graph, _ = self._correr(
            m, cfg(dry_run=False), ClienteFalso(self._RASCUNHAR), graph=graph
        )
        self.assertEqual(resultado, "rascunhado")
        linha = self._linha(m["message_id"])
        self.assertEqual(linha["acao"], "rascunhar")
        self.assertEqual(linha["rascunho_id"], "")
        # Sem rascunho criado, marcar "IA-Rascunhado" seria enganador -- por
        # isso não se tenta.
        self.assertNotIn("marcar", [c[0] for c in graph.chamadas])

    def test_erro_a_marcar_rascunho_nao_derruba_a_passagem(self) -> None:
        m = msg()
        graph = GraphFalso(marcar=RuntimeError("Graph 500: instável"))
        resultado, _, _ = self._correr(
            m, cfg(dry_run=False), ClienteFalso(self._RASCUNHAR), graph=graph
        )
        self.assertEqual(resultado, "rascunhado")
        self.assertEqual(self._linha(m["message_id"])["rascunho_id"], "AAMk-fake")

    def test_rascunho_parcial_marca_as_duas_categorias(self) -> None:
        m = msg()
        resultado, graph, _ = self._correr(
            m, cfg(dry_run=False, respostas_parciais=True), ClienteFalso(self._RASCUNHAR_PARCIAL)
        )
        self.assertEqual(resultado, "rascunhado-parcial")
        marcas = [c[2] for c in graph.chamadas if c[0] == "marcar"]
        self.assertEqual(marcas, ["IA-Rascunhado", "Precisa de humano"])
        self.assertTrue(self._linha(m["message_id"])["por_responder"])

    def test_rascunhar_com_corpo_vazio_e_rebaixado_a_escalar(self) -> None:
        """O modelo escolheu "rascunhar" mas não escreveu nada -- não pode
        sair como se fosse uma resposta. Vira escalação, categoria OUTRO."""
        m = msg()
        resultado, _, _ = self._correr(m, cfg(), ClienteFalso(self._RASCUNHAR_CORPO_VAZIO))
        self.assertEqual(resultado, "escalado")
        linha = self._linha(m["message_id"])
        self.assertEqual(linha["acao"], "escalar")
        self.assertEqual(linha["categoria"], "OUTRO")
        self.assertEqual(linha["motivo"], "modelo escolheu rascunhar mas devolveu corpo vazio")

    def test_corpo_vazio_a_primeira_repete_a_chamada_e_recupera_o_rascunho(self) -> None:
        """C-4. Um "rascunhar" com o corpo vazio é a saída a degenerar, não uma
        decisão: o modelo já decidiu que sabia responder. Entre 01 e 13/09/2026
        isto aconteceu quatro vezes e as quatro perderam o rascunho -- o código
        rebaixava-as a escalar com categoria OUTRO. Repete-se uma vez."""
        cliente = ClienteFalso([self._RASCUNHAR_CORPO_VAZIO, self._RASCUNHAR])
        m = msg()
        resultado, _, _ = self._correr(m, cfg(), cliente)
        self.assertEqual(resultado, "rascunhado")
        self.assertEqual(len(cliente.pedidos), 2)
        linha = self._linha(m["message_id"])
        self.assertEqual(linha["acao"], "rascunhar")
        self.assertIn("24 a 48 horas", linha["corpo"])

    def test_corpo_vazio_nas_duas_continua_a_rebaixar_a_escalar(self) -> None:
        """A repetição não pode virar uma forma de inventar uma resposta: se a
        segunda também vier vazia, fica o rebaixamento de sempre."""
        cliente = ClienteFalso([self._RASCUNHAR_CORPO_VAZIO, self._RASCUNHAR_CORPO_VAZIO])
        m = msg()
        resultado, _, _ = self._correr(m, cfg(), cliente)
        self.assertEqual(resultado, "escalado")
        self.assertEqual(len(cliente.pedidos), 2)
        linha = self._linha(m["message_id"])
        self.assertEqual(linha["categoria"], "OUTRO")
        self.assertEqual(linha["motivo"], "modelo escolheu rascunhar mas devolveu corpo vazio")

    def test_escalar_de_corpo_vazio_nao_repete_a_chamada(self) -> None:
        """A repetição é só para o "rascunhar" degenerado. Um escalado com o
        corpo vazio é uma das três situações deliberadas do prompt -- repetir
        seria pagar uma segunda chamada para pedir ao modelo que dissesse
        alguma coisa quando a decisão certa é ficar calado."""
        cliente = ClienteFalso(self._ESCALAR_SEM_RESPOSTA)
        self._correr(msg(), cfg(dry_run=False), cliente)
        self.assertEqual(len(cliente.pedidos), 1)

    def test_data_de_compromisso_degenerada_nao_entra_no_registo(self) -> None:
        """C-4, rede por baixo da reordenação: o que transborda para o último
        campo do esquema não pode ir parar ao pedido do email seguinte."""
        decisao = {
            **self._RASCUNHAR, "compromisso_tipo": "reembolso",
            "compromisso_descricao": "reembolso do valor pago",
            "compromisso_estado": "pendente",
            "compromisso_data": '2026-09-17","por_responder":"","urgencia":"nao',
        }
        m = msg()
        self._correr(m, cfg(), ClienteFalso(decisao))
        data = self.con.execute(
            "SELECT data_prometida FROM compromissos WHERE conversation_id = ?",
            (m["conversation_id"],),
        ).fetchone()[0]
        self.assertEqual(data, "2026-09-17")

    # --- Aplicação da decisão: escalar -----------------------------------

    def test_escalar_sem_resposta_nao_cria_rascunho(self) -> None:
        """Sem nada seguro a dizer, o corpo vem vazio: fica só a marca."""
        cliente = ClienteFalso(self._ESCALAR_SEM_RESPOSTA)
        m = msg()
        resultado, graph, _ = self._correr(m, cfg(dry_run=False), cliente)
        self.assertEqual(resultado, "escalado")
        self.assertNotIn("criar_rascunho", [c[0] for c in graph.chamadas])
        self.assertEqual([c[2] for c in graph.chamadas if c[0] == "marcar"],
                          ["Precisa de humano", "Falta regra"])
        self.assertEqual(self._linha(m["message_id"])["lacuna_tema"], "prazo Madeira")

    def test_escalar_com_resposta_cria_rascunho(self) -> None:
        cliente = ClienteFalso(self._ESCALAR)
        m = msg()
        resultado, graph, _ = self._correr(m, cfg(dry_run=False), cliente)
        self.assertEqual(resultado, "escalado")
        criados = [c for c in graph.chamadas if c[0] == "criar_rascunho"]
        self.assertEqual(len(criados), 1)
        self.assertIn("Vamos verificar se conseguimos", criados[0][2])
        self.assertEqual(self._linha(m["message_id"])["rascunho_id"], "AAMk-fake")

    def test_escalar_faz_uma_so_chamada_ao_modelo(self) -> None:
        """O dossiê era uma segunda chamada por cada caso escalado. Removido a
        01/09/2026: a resposta de retenção passou a sair na primeira."""
        cliente = ClienteFalso(self._ESCALAR)
        self._correr(msg(), cfg(dry_run=False), cliente)
        self.assertEqual(len(cliente.pedidos), 1)

    def test_corpo_do_escalado_fica_gravado(self) -> None:
        """Antes ficava em dossie_resposta e a medição de deriva, que compara
        pelo corpo, nunca chegava aos casos escalados."""
        cliente = ClienteFalso(self._ESCALAR)
        m = msg()
        self._correr(m, cfg(dry_run=False), cliente)
        self.assertIn("Vamos verificar se conseguimos",
                      self._linha(m["message_id"])["corpo"])

    # --- Rede de segurança: COMPROMISSO_ANTERIOR com corpo vazio ----------

    def test_marta_compromisso_anterior_confianca_exata_corpo_vazio_recebe_retencao(self) -> None:
        """Reprodução do caso de produção: email e encomenda batem exatamente
        (mesmo email do remetente e da compra), o modelo devolve corpo vazio
        e a rede de segurança substitui pela resposta de retenção fixa."""
        shopify = ShopifyFalsa(por_numero=[encomenda_falsa(
            customer={"first_name": "Marta", "last_name": "Alves", "phone": None})])
        cliente = ClienteFalso(self._ESCALAR_COMPROMISSO_ANTERIOR_VAZIO)
        m = msg(nome="Marta Exemplo", assunto="Troca de Inpods Pro",
                corpo="Já receberam a troca que enviei? Quando expedem os novos da "
                      "encomenda 71910?")
        resultado, graph, _ = self._correr(m, cfg(dry_run=False), cliente, shopify=shopify)
        self.assertEqual(resultado, "escalado")
        self.assertEqual(len(cliente.pedidos), 1)  # sem segunda chamada ao modelo
        criados = [c for c in graph.chamadas if c[0] == "criar_rascunho"]
        self.assertEqual(len(criados), 1)
        corpo_gravado = self._linha(m["message_id"])["corpo"]
        self.assertIn("verificar internamente", corpo_gravado)
        # Nunca inventa estado, data ou resultado.
        self.assertNotIn("recebemos", corpo_gravado.lower())
        self.assertNotIn("confirmamos", corpo_gravado.lower())
        self.assertFalse(any(c.isdigit() for c in corpo_gravado))

    def test_compromisso_anterior_confianca_alta_corpo_vazio_recebe_retencao(self) -> None:
        """Identidade confirmada por nome completo (sem o email bater): a
        rede de segurança também dispara em confiança "alta", não só "exata"."""
        shopify = ShopifyFalsa(por_numero=[encomenda_falsa(
            customer={"first_name": "Marta", "last_name": "Pinho", "phone": None})])
        cliente = ClienteFalso(self._ESCALAR_COMPROMISSO_ANTERIOR_VAZIO)
        m = msg(de="marta.p@outro.pt", nome="Marta Pinho",
                corpo="Já receberam a troca que enviei? Quando expedem os novos da "
                      "encomenda 71910?")
        resultado, graph, _ = self._correr(m, cfg(dry_run=False), cliente, shopify=shopify)
        self.assertEqual(resultado, "escalado")
        self.assertEqual(len(cliente.pedidos), 1)
        criados = [c for c in graph.chamadas if c[0] == "criar_rascunho"]
        self.assertEqual(len(criados), 1)
        self.assertIn("verificar internamente", self._linha(m["message_id"])["corpo"])

    def test_compromisso_anterior_confianca_nenhuma_mantem_corpo_vazio(self) -> None:
        """Sem encomenda correspondente (uma das 3 exceções legítimas do
        prompt): a rede de segurança não deve inventar uma resposta."""
        shopify = ShopifyFalsa(por_numero=[])
        cliente = ClienteFalso(self._ESCALAR_COMPROMISSO_ANTERIOR_VAZIO)
        m = msg(corpo="Já receberam a troca que enviei da encomenda 99999?")
        resultado, graph, _ = self._correr(m, cfg(dry_run=False), cliente, shopify=shopify)
        self.assertEqual(resultado, "escalado")
        self.assertNotIn("criar_rascunho", [c[0] for c in graph.chamadas])
        self.assertEqual(self._linha(m["message_id"])["corpo"], "")

    def test_compromisso_anterior_confianca_media_mantem_corpo_vazio(self) -> None:
        """Identidade não confirmada (a outra exceção legítima): número bate,
        mas nem o email nem outro indício ligam a encomenda a quem escreveu."""
        shopify = ShopifyFalsa(por_numero=[encomenda_falsa()])
        cliente = ClienteFalso(self._ESCALAR_COMPROMISSO_ANTERIOR_VAZIO)
        m = msg(de="outra.pessoa@gmail.com", nome="X",
                corpo="Já receberam a troca que enviei da encomenda 71910?")
        resultado, graph, _ = self._correr(m, cfg(dry_run=False), cliente, shopify=shopify)
        self.assertEqual(resultado, "escalado")
        self.assertNotIn("criar_rascunho", [c[0] for c in graph.chamadas])
        self.assertEqual(self._linha(m["message_id"])["corpo"], "")

    def test_compromisso_anterior_confianca_alta_com_corpo_nao_e_alterado(self) -> None:
        """A rede de segurança só entra em ação com corpo vazio -- uma
        resposta que o modelo já escreveu fica exatamente como veio."""
        shopify = ShopifyFalsa(por_numero=[encomenda_falsa()])
        escalar_com_corpo = {
            "acao": "escalar", "motivo": "cliente pergunta estado",
            "corpo": "Boa tarde,\n\nVamos verificar internamente se conseguimos "
                     "confirmar o ponto de situação.",
            "categoria": "COMPROMISSO_ANTERIOR",
        }
        cliente = ClienteFalso(escalar_com_corpo)
        m = msg(corpo="Já receberam a troca que enviei da encomenda 71910?")
        resultado, _, _ = self._correr(m, cfg(dry_run=False), cliente, shopify=shopify)
        self.assertEqual(resultado, "escalado")
        self.assertEqual(self._linha(m["message_id"])["corpo"], escalar_com_corpo["corpo"])

    def test_urgente_acrescenta_a_etiqueta(self) -> None:
        cliente = ClienteFalso(self._ESCALAR_URGENTE)
        m = msg()
        _, graph, _ = self._correr(m, cfg(dry_run=False), cliente)
        self.assertEqual([c[2] for c in graph.chamadas if c[0] == "marcar"],
                          ["Precisa de humano", "Decisão", "Urgente"])
        self.assertEqual(self._linha(m["message_id"])["urgencia"], "sim")

    def test_o_primeiro_escalamento_do_fio_nao_leva_seguimento(self) -> None:
        """C-1, o lado que não pode regredir: um caso novo continua a chegar
        com as etiquetas de sempre."""
        m = msg()
        _, graph, _ = self._correr(m, cfg(dry_run=False), ClienteFalso(self._ESCALAR))
        self.assertEqual([c[2] for c in graph.chamadas if c[0] == "marcar"],
                          ["Precisa de humano", "Ação na encomenda"])

    def test_segundo_escalamento_do_mesmo_fio_leva_seguimento(self) -> None:
        """C-1. O cliente volta a escrever no mesmo fio, o caso continua na
        pilha do lojista e o email escala outra vez -- é o padrão de 213 dos
        411 escalamentos do mês. Continua a escalar, mas deixa de chegar
        indistinguível de um caso novo."""
        self._correr(msg(), cfg(dry_run=False), ClienteFalso(self._ESCALAR))
        segundo = msg(message_id="<def@mail.gmail.com>", id="AAMk-2",
                      corpo="Então, já têm novidades?")
        resultado, graph, _ = self._correr(segundo, cfg(dry_run=False),
                                           ClienteFalso(self._ESCALAR))
        self.assertEqual(resultado, "escalado")
        self.assertEqual([c[2] for c in graph.chamadas if c[0] == "marcar"],
                          ["Precisa de humano", "Ação na encomenda", "Seguimento"])
        # A decisão é a mesma de sempre: escala, com a resposta de retenção.
        self.assertEqual(self._linha(segundo["message_id"])["acao"], "escalar")
        self.assertIn("criar_rascunho", [c[0] for c in graph.chamadas])

    def test_segundo_escalamento_com_outro_pedido_nao_leva_seguimento(self) -> None:
        """O mesmo fio, mas o cliente passou a invocar direitos legais: mudou o
        pedido, e tratá-lo como repetição fá-lo-ia descer na fila."""
        self._correr(msg(), cfg(dry_run=False), ClienteFalso(self._ESCALAR))
        segundo = msg(message_id="<def@mail.gmail.com>", id="AAMk-2")
        _, graph, _ = self._correr(segundo, cfg(dry_run=False),
                                   ClienteFalso(self._ESCALAR_URGENTE))
        self.assertEqual([c[2] for c in graph.chamadas if c[0] == "marcar"],
                          ["Precisa de humano", "Decisão", "Urgente"])

    def test_rascunho_nunca_leva_seguimento(self) -> None:
        """A etiqueta é da fila de quem revê. Um email respondido sozinho não
        entra nela."""
        self._correr(msg(), cfg(dry_run=False), ClienteFalso(self._ESCALAR))
        segundo = msg(message_id="<def@mail.gmail.com>", id="AAMk-2")
        _, graph, _ = self._correr(segundo, cfg(dry_run=False),
                                   ClienteFalso(self._RASCUNHAR))
        marcas = [c[2] for c in graph.chamadas if c[0] == "marcar"]
        self.assertEqual(marcas, ["IA-Rascunhado"])

    def test_erro_a_criar_rascunho_sugerido_nao_derruba_a_passagem(self) -> None:
        cliente = ClienteFalso(self._ESCALAR)
        m = msg()
        graph = GraphFalso(criar_rascunho=RuntimeError("Graph 500: instável"))
        resultado, _, _ = self._correr(m, cfg(dry_run=False), cliente, graph=graph)
        self.assertEqual(resultado, "escalado")
        # O registo já tinha corrido antes da tentativa de rascunho -- fica
        # sem rascunho_id, mas não se perde a escalação em si.
        self.assertEqual(self._linha(m["message_id"])["rascunho_id"], "")

    def test_erro_a_marcar_precisa_de_humano_nao_derruba_a_passagem(self) -> None:
        cliente = ClienteFalso(self._ESCALAR)
        m = msg()
        graph = GraphFalso(marcar=RuntimeError("Graph 500: instável"))
        resultado, _, _ = self._correr(m, cfg(dry_run=False), cliente, graph=graph)
        self.assertEqual(resultado, "escalado")
        self.assertEqual(self._linha(m["message_id"])["rascunho_id"], "AAMk-fake")

    def test_escalar_em_dry_run_nao_escreve_na_caixa(self) -> None:
        cliente = ClienteFalso(self._ESCALAR)
        m = msg()
        resultado, graph, _ = self._correr(m, cfg(dry_run=True), cliente)
        self.assertEqual(resultado, "escalado")
        nomes = [c[0] for c in graph.chamadas]
        self.assertNotIn("criar_rascunho", nomes)
        self.assertNotIn("marcar", nomes)
        # Mas fica gravado -- dry_run só afeta a caixa, não o registo.
        self.assertEqual(self._linha(m["message_id"])["acao"], "escalar")

    def test_pre_rascunhos_desligado_nao_prepara_texto(self) -> None:
        cliente = ClienteFalso(self._ESCALAR)
        m = msg()
        _, graph, _ = self._correr(m, cfg(dry_run=False, pre_rascunhos=False), cliente)
        self.assertNotIn("criar_rascunho", [c[0] for c in graph.chamadas])
        self.assertEqual(self._linha(m["message_id"])["corpo"], "")

    # --- Nota interna (ENABLE_INTERNAL_NOTES) ------------------------------
    #
    # Regra que atravessa todos estes testes: UM createReply por email, na
    # conversa do cliente, nunca uma segunda mensagem em Rascunhos. A nota é
    # um bloco dentro desse rascunho, a seguir à resposta (parcial) ou sozinha
    # (escalado sem resposta nenhuma).

    def _rascunhos(self, graph) -> list[tuple]:
        return [c for c in graph.chamadas if c[0] == "criar_rascunho"]

    def test_completo_com_flag_ligada_nao_leva_nota(self) -> None:
        """Um email respondido por inteiro (por_responder vazio) continua a
        ser um rascunho normal: só o texto para o cliente."""
        cliente = ClienteFalso(self._RASCUNHAR)
        m = msg()
        resultado, graph, _ = self._correr(
            m, cfg(dry_run=False, notas_internas=True), cliente)
        self.assertEqual(resultado, "rascunhado")
        criados = self._rascunhos(graph)
        self.assertEqual(len(criados), 1)
        self.assertEqual(criados[0][3], "")            # sem bloco de nota
        self.assertNotIn("NOTA INTERNA", criados[0][2])
        linha = self._linha(m["message_id"])
        self.assertEqual(linha["nota_interna_texto"], "")
        self.assertEqual(linha["nota_interna_id"], "")

    def test_parcial_leva_resposta_e_nota_no_mesmo_rascunho(self) -> None:
        cliente = ClienteFalso(self._RASCUNHAR_PARCIAL)
        m = msg()
        resultado, graph, _ = self._correr(
            m, cfg(dry_run=False, notas_internas=True), cliente)
        self.assertEqual(resultado, "rascunhado-parcial")
        criados = self._rascunhos(graph)
        self.assertEqual(len(criados), 1)              # um só createReply
        corpo_html, nota_html = criados[0][2], criados[0][3]
        # A resposta segura vai na parte de cima, a nota na de baixo.
        self.assertIn("As entregas demoram 24 a 48 horas", corpo_html)
        self.assertNotIn("NOTA INTERNA", corpo_html)
        self.assertIn(NOTA_INTERNA_CABECALHO, para_texto(nota_html))
        self.assertIn(NOTA_INTERNA_RODAPE, para_texto(nota_html))
        # por_responder refletido, rotulado como parte por tratar.
        self.assertIn("Parte por tratar: pediu também um desconto por fidelidade",
                      para_texto(nota_html))
        self.assertIn("Ação necessária:", para_texto(nota_html))
        # O que fica gravado como resposta é só o texto do cliente.
        linha = self._linha(m["message_id"])
        self.assertNotIn("NOTA INTERNA", linha["corpo"])
        self.assertIn("Parte por tratar", linha["nota_interna_texto"])
        self.assertEqual(linha["rascunho_id"], "AAMk-fake")
        self.assertEqual(linha["nota_interna_id"], "")

    def test_parcial_com_flag_desligada_fica_como_antes(self) -> None:
        cliente = ClienteFalso(self._RASCUNHAR_PARCIAL)
        m = msg()
        resultado, graph, _ = self._correr(
            m, cfg(dry_run=False, notas_internas=False), cliente)
        self.assertEqual(resultado, "rascunhado-parcial")
        criados = self._rascunhos(graph)
        self.assertEqual(len(criados), 1)
        self.assertEqual(criados[0][3], "")
        # As duas etiquetas de sempre, nem mais nem menos.
        self.assertEqual([c[2] for c in graph.chamadas if c[0] == "marcar"],
                         ["IA-Rascunhado", "Precisa de humano"])
        self.assertEqual(self._linha(m["message_id"])["nota_interna_texto"], "")

    def test_nota_interna_desligada_por_omissao_nao_cria_nada(self) -> None:
        """A flag é desligada por omissão: nada muda em relação ao
        comportamento anterior a esta funcionalidade."""
        cliente = ClienteFalso(self._ESCALAR_SEM_RESPOSTA)
        m = msg()
        resultado, graph, _ = self._correr(
            m, cfg(dry_run=False, notas_internas=False), cliente)
        self.assertEqual(resultado, "escalado")
        self.assertEqual(self._rascunhos(graph), [])
        self.assertEqual([c[2] for c in graph.chamadas if c[0] == "marcar"],
                         ["Precisa de humano", "Falta regra"])
        linha = self._linha(m["message_id"])
        self.assertEqual(linha["nota_interna_id"], "")
        self.assertEqual(linha["nota_interna_texto"], "")

    def test_corpo_vazio_cria_um_rascunho_so_com_a_nota(self) -> None:
        cliente = ClienteFalso(self._ESCALAR_SEM_RESPOSTA)
        m = msg()
        resultado, graph, _ = self._correr(
            m, cfg(dry_run=False, notas_internas=True), cliente)
        self.assertEqual(resultado, "escalado")
        criados = self._rascunhos(graph)
        self.assertEqual(len(criados), 1)
        self.assertEqual(criados[0][1], m["id"])       # na conversa do cliente
        self.assertEqual(criados[0][2], "")            # sem resposta nenhuma
        texto = para_texto(criados[0][3])
        self.assertIn(NOTA_INTERNA_CABECALHO, texto)
        self.assertIn(NOTA_INTERNA_RODAPE, texto)
        self.assertNotIn("Parte por tratar", texto)    # não é um parcial
        # "Nota interna" e nunca "IA-Rascunhado": não há resposta pronta.
        self.assertEqual([c[2] for c in graph.chamadas if c[0] == "marcar"],
                         ["Precisa de humano", "Falta regra", "Nota interna"])
        linha = self._linha(m["message_id"])
        self.assertEqual(linha["corpo"], "")
        self.assertEqual(linha["rascunho_id"], "")     # não é resposta preparada
        self.assertEqual(linha["nota_interna_id"], "AAMk-fake")
        self.assertIn("Falta regra", linha["nota_interna_texto"])
        self.assertIn("prazo Madeira", linha["nota_interna_texto"])

    def test_nota_interna_nunca_usa_o_motivo_livre_do_modelo(self) -> None:
        """O "motivo" é a justificação do modelo -- pode ser uma inferência
        errada, e sob o rótulo "Motivo:" passaria por facto verificado."""
        for decisao in (self._ESCALAR_SEM_RESPOSTA, self._RASCUNHAR_PARCIAL):
            with self.subTest(acao=decisao["acao"]):
                m = msg(message_id="<" + decisao["acao"] + "@x>")
                _, graph, _ = self._correr(
                    m, cfg(dry_run=False, notas_internas=True), ClienteFalso(decisao))
                nota = self._linha(m["message_id"])["nota_interna_texto"]
                self.assertNotEqual(nota, "")
                self.assertNotIn(decisao["motivo"], nota)
                self.assertNotIn(decisao["motivo"], self._rascunhos(graph)[0][3])

    def test_copy_deterministica_por_categoria(self) -> None:
        """A mesma categoria dá sempre o mesmo motivo e a mesma ação, e a
        linguagem não afirma nada que a consulta não tenha provado."""
        nota = montar_nota_interna({"categoria": "DADOS_ENCOMENDA_EM_FALTA"}, "71910")
        self.assertIn(MOTIVO_NOTA_INTERNA["DADOS_ENCOMENDA_EM_FALTA"], nota)
        self.assertIn(ACAO_HUMANA_NOTA_INTERNA["DADOS_ENCOMENDA_EM_FALTA"], nota)
        # Nunca "não existe no Shopify" -- a consulta é que pode ter falhado.
        self.assertNotIn("Shopify", nota)
        self.assertNotIn("não existe", nota)
        # O número é do que o cliente escreveu, não um facto validado.
        self.assertIn("Número de encomenda mencionado: 71910", nota)
        self.assertEqual(nota, montar_nota_interna(
            {"categoria": "DADOS_ENCOMENDA_EM_FALTA"}, "71910"))

    def test_categoria_outro_tem_motivo_e_acao_necessaria_na_nota(self) -> None:
        """OUTRO não é caso raro aqui -- é o destino do rebaixamento de
        'rascunhar' com corpo vazio, provavelmente a categoria mais comum a
        chegar a este ramo. Ao contrário de ETIQUETAS, o dict da nota não a
        pode omitir."""
        outro_sem_resposta = {**self._ESCALAR_SEM_RESPOSTA, "categoria": "OUTRO",
                              "lacuna_tema": "", "lacuna_em_falta": ""}
        cliente = ClienteFalso(outro_sem_resposta)
        m = msg()
        self._correr(m, cfg(dry_run=False, notas_internas=True), cliente)
        texto = self._linha(m["message_id"])["nota_interna_texto"]
        self.assertIn("Motivo:", texto)
        self.assertIn("Ação necessária:", texto)
        self.assertNotIn("Categoria:", texto)  # ETIQUETAS omite OUTRO de propósito

    def test_nota_interna_grava_uma_so_linha_por_email(self) -> None:
        """Pedido explícito na revisão do plano: nota_interna_texto viaja
        dentro do único registar() já existente, nunca um segundo INSERT OR
        REPLACE para o mesmo email."""
        cliente = ClienteFalso(self._ESCALAR_SEM_RESPOSTA)
        m = msg()
        self._correr(m, cfg(dry_run=False, notas_internas=True), cliente)
        total = self.con.execute(
            "SELECT COUNT(*) FROM processados WHERE message_id = ?", (m["message_id"],)
        ).fetchone()[0]
        self.assertEqual(total, 1)

    def test_nota_interna_nao_dispara_so_por_pre_rascunhos_desligado(self) -> None:
        """Tranca o bug apanhado na revisão do plano: resposta_sugerida vazia
        por pre_rascunhos=False não é o mesmo que corpo vazio -- o modelo
        tinha resposta boa, a nota não é para este caso."""
        cliente = ClienteFalso(self._ESCALAR)
        m = msg()
        _, graph, _ = self._correr(
            m, cfg(dry_run=False, pre_rascunhos=False, notas_internas=True), cliente)
        self.assertEqual(self._rascunhos(graph), [])
        self.assertEqual(self._linha(m["message_id"])["nota_interna_texto"], "")

    def test_nota_interna_nao_dispara_quando_rede_de_seguranca_preenche_corpo(self) -> None:
        shopify = ShopifyFalsa(por_numero=[encomenda_falsa(
            customer={"first_name": "Marta", "last_name": "Alves", "phone": None})])
        cliente = ClienteFalso(self._ESCALAR_COMPROMISSO_ANTERIOR_VAZIO)
        m = msg(nome="Marta Exemplo", assunto="Troca de Inpods Pro",
                corpo="Já receberam a troca que enviei? Quando expedem os novos da "
                      "encomenda 71910?")
        resultado, graph, _ = self._correr(
            m, cfg(dry_run=False, notas_internas=True), cliente, shopify=shopify)
        self.assertEqual(resultado, "escalado")
        criados = self._rascunhos(graph)
        self.assertEqual(len(criados), 1)
        self.assertIn("verificar internamente", criados[0][2])
        self.assertEqual(criados[0][3], "")
        self.assertEqual(self._linha(m["message_id"])["nota_interna_texto"], "")

    def test_nota_interna_em_dry_run_nao_escreve_na_caixa(self) -> None:
        for decisao in (self._ESCALAR_SEM_RESPOSTA, self._RASCUNHAR_PARCIAL):
            with self.subTest(acao=decisao["acao"]):
                m = msg(message_id="<dry-" + decisao["acao"] + "@x>")
                _, graph, _ = self._correr(
                    m, cfg(dry_run=True, notas_internas=True), ClienteFalso(decisao))
                nomes = [c[0] for c in graph.chamadas]
                self.assertNotIn("criar_rascunho", nomes)
                self.assertNotIn("marcar", nomes)
                # Mas fica gravado -- dry_run só afeta a caixa, não o registo.
                linha = self._linha(m["message_id"])
                self.assertNotEqual(linha["nota_interna_texto"], "")
                self.assertEqual(linha["nota_interna_id"], "")

    def test_erro_a_criar_o_rascunho_da_nota_nao_derruba_a_passagem(self) -> None:
        """Pedido explícito na revisão: falha do Graph não perde nem duplica
        o registo -- fica exatamente como o único registar() já o tinha
        deixado, só sem nota_interna_id."""
        cliente = ClienteFalso(self._ESCALAR_SEM_RESPOSTA)
        m = msg()
        graph = GraphFalso(criar_rascunho=RuntimeError("Graph 500: instável"))
        resultado, _, _ = self._correr(
            m, cfg(dry_run=False, notas_internas=True), cliente, graph=graph)
        self.assertEqual(resultado, "escalado")
        linha = self._linha(m["message_id"])
        self.assertNotEqual(linha["nota_interna_texto"], "")
        self.assertEqual(linha["nota_interna_id"], "")
        total = self.con.execute(
            "SELECT COUNT(*) FROM processados WHERE message_id = ?", (m["message_id"],)
        ).fetchone()[0]
        self.assertEqual(total, 1)

    def test_erro_a_marcar_nao_bloqueia_nem_e_confundido_com_erro_na_nota(self) -> None:
        """Uma falha só na etiqueta "Nota interna" (marcar()) não pode
        aparecer como falha a criar o rascunho -- são duas tentativas
        separadas (ver o comentário em processar()). O rascunho fica criado."""
        cliente = ClienteFalso(self._ESCALAR_SEM_RESPOSTA)
        m = msg()
        graph = GraphFalso(marcar=RuntimeError("Graph 500: instável"))
        resultado, _, _ = self._correr(
            m, cfg(dry_run=False, notas_internas=True), cliente, graph=graph)
        self.assertEqual(resultado, "escalado")
        self.assertEqual(len(self._rascunhos(graph)), 1)
        self.assertEqual(self._linha(m["message_id"])["nota_interna_id"], "AAMk-fake")

    def test_compromisso_anterior_sem_encomenda_leva_nota_da_categoria_certa(self) -> None:
        """A rede de segurança não dispara sem encomenda confiável: fica sem
        corpo, e a nota tem de falar de compromisso anterior, não de OUTRO."""
        cliente = ClienteFalso(self._ESCALAR_COMPROMISSO_ANTERIOR_VAZIO)
        m = msg()
        resultado, graph, _ = self._correr(
            m, cfg(dry_run=False, notas_internas=True), cliente)
        self.assertEqual(resultado, "escalado")
        nota = self._linha(m["message_id"])["nota_interna_texto"]
        self.assertIn(MOTIVO_NOTA_INTERNA["COMPROMISSO_ANTERIOR"], nota)
        self.assertIn(ACAO_HUMANA_NOTA_INTERNA["COMPROMISSO_ANTERIOR"], nota)
        self.assertIn("Já prometido", nota)
        self.assertEqual(len(self._rascunhos(graph)), 1)

    def test_saltar_do_modelo_e_registado(self) -> None:
        m = msg(corpo="Reserve já o seu stand na feira 2027")
        resultado, _, _ = self._correr(m, cfg(), ClienteFalso(self._SALTAR))
        self.assertEqual(resultado, "saltado")
        self.assertEqual(self._linha(m["message_id"])["acao"], "saltar")

    def test_erro_no_modelo_devolve_falhado_sem_registar(self) -> None:
        m = msg()
        cliente = ClienteFalso(self._SALTAR, rebenta=True)
        resultado, _, _ = self._correr(m, cfg(), cliente)
        self.assertEqual(resultado, "falhado")
        self.assertFalse(ja_processado(self.con, m["message_id"]))


class FecharCiclo(unittest.TestCase):
    """medir_deriva.py --fechar-ciclo -- fecho de ciclo do draft pelo id,
    sem chamar o Claude. A parte que decide se um rascunho foi aceite tal e
    qual, editado, ou apagado, é a única com lógica a proteger; o resto do
    ficheiro só imprime."""

    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)

    def _semear(self, message_id: str, corpo: str, rascunho_id: str, **over) -> None:
        m = msg(message_id=message_id)
        registar(self.con, m, "rascunhar", "sabia responder", corpo,
                 rascunho_id=rascunho_id, **over)

    def _resultado(self, message_id: str) -> tuple[str, object]:
        linha = self.con.execute(
            "SELECT resultado_estado, resultado_semelhanca FROM processados "
            "WHERE message_id = ?", (message_id,)
        ).fetchone()
        return linha

    def test_rascunho_apagado(self) -> None:
        self._semear("<a@x>", "Boa tarde,\n\nO seu artigo já foi enviado.", "D1")
        graph = GraphFalso(detalhe_rascunho=None)
        fechar_ciclo(graph, cfg(), self.con, 0)
        estado, sem = self._resultado("<a@x>")
        self.assertEqual(estado, "apagado")
        self.assertIsNone(sem)

    def test_rascunho_ainda_pendente(self) -> None:
        self._semear("<a@x>", "Boa tarde,\n\nO seu artigo já foi enviado.", "D1")
        graph = GraphFalso(detalhe_rascunho={"sentDateTime": None, "body": {"content": ""}})
        fechar_ciclo(graph, cfg(), self.con, 0)
        estado, sem = self._resultado("<a@x>")
        self.assertEqual(estado, "pendente")
        self.assertIsNone(sem)

    def test_rascunho_enviado_tal_e_qual(self) -> None:
        corpo = "Boa tarde,\n\nO seu artigo já foi enviado.\n\nCumprimentos,\nA Loja"
        self._semear("<a@x>", corpo, "D1")
        graph = GraphFalso(detalhe_rascunho={
            "sentDateTime": "2026-08-27T10:00:00Z",
            "body": {"content": f"<html><body><p>{corpo}</p></body></html>"},
        })
        fechar_ciclo(graph, cfg(), self.con, 0)
        estado, sem = self._resultado("<a@x>")
        self.assertEqual(estado, "enviado-tal-e-qual")
        self.assertGreaterEqual(sem, 90.0)

    def test_rascunho_enviado_editado(self) -> None:
        self._semear("<a@x>", "Boa tarde,\n\nO seu artigo já foi enviado.", "D1")
        graph = GraphFalso(detalhe_rascunho={
            "sentDateTime": "2026-08-27T10:00:00Z",
            "body": {"content": "<p>Boa tarde. Afinal ainda não foi enviado, "
                                 "peço desculpa pelo erro, vamos verificar já.</p>"},
        })
        fechar_ciclo(graph, cfg(), self.con, 0)
        estado, sem = self._resultado("<a@x>")
        self.assertEqual(estado, "enviado-editado")
        self.assertLess(sem, 90.0)

    def test_sem_rascunho_id_nunca_e_verificado(self) -> None:
        self._semear("<a@x>", "texto", "")  # rascunho_id vazio: nunca criado
        graph = GraphFalso(detalhe_rascunho=None)
        fechar_ciclo(graph, cfg(), self.con, 0)
        self.assertEqual(graph.chamadas, [])
        self.assertEqual(self._resultado("<a@x>"), (None, None))

    def test_ja_resolvido_nao_e_reverificado(self) -> None:
        self._semear("<a@x>", "texto", "D1")
        self.con.execute(
            "UPDATE processados SET resultado_estado = 'apagado' WHERE message_id = '<a@x>'"
        )
        self.con.commit()
        graph = GraphFalso(detalhe_rascunho={"sentDateTime": "2026-08-27T10:00:00Z", "body": {}})
        fechar_ciclo(graph, cfg(), self.con, 0)
        self.assertEqual(graph.chamadas, [])  # não voltou a perguntar ao Graph

    def test_pendente_e_reverificado_na_proxima_corrida(self) -> None:
        """Diferente de 'apagado'/'enviado-*', que são estados finais --
        'pendente' significa que ainda pode mudar, por isso continua a ser
        candidato nas corridas seguintes."""
        self._semear("<a@x>", "texto", "D1")
        self.con.execute(
            "UPDATE processados SET resultado_estado = 'pendente' WHERE message_id = '<a@x>'"
        )
        self.con.commit()
        graph = GraphFalso(detalhe_rascunho=None)
        fechar_ciclo(graph, cfg(), self.con, 0)
        # Três chamadas e não uma, desde 07/09/2026: o id não resolve e a
        # seguir procura-se a resposta no fio (buscar_email + resposta_real).
        self.assertEqual(len(graph.chamadas), 3)
        self.assertEqual(self._resultado("<a@x>")[0], "apagado")


    def test_apagado_pelo_id_mas_respondido_no_fio(self) -> None:
        """O caso que punha 184 de 190 rascunhos em "apagado". O id do Graph
        tem âmbito de pasta e deixa de resolver quando a mensagem é arrumada
        (ver a nota em Graph._converter); o lojista apaga o rascunho e
        responde de novo. O cliente foi respondido, e é isso que conta."""
        corpo = "Boa tarde,\n\nO seu artigo já foi enviado.\n\nCumprimentos,\nA Loja"
        self._semear("<a@x>", corpo, "D1")
        graph = GraphFalso(detalhe_rascunho=None, pedir_respostas={
            "internetMessageId": {"value": [{
                "id": "AAMk-1", "internetMessageId": "<a@x>",
                "conversationId": "conv-1",
                "receivedDateTime": "2026-08-27T09:00:00Z",
                "from": {"emailAddress": {"address": "cliente@gmail.com"}},
            }]},
            "conversationId": {"value": [{
                "receivedDateTime": "2026-08-27T10:00:00Z",
                "from": {"emailAddress": {"address": CAIXA}},
                "body": {"content": f"<p>{corpo}</p>"},
            }]},
        })
        fechar_ciclo(graph, cfg(), self.con, 0)
        estado, sem = self._resultado("<a@x>")
        self.assertEqual(estado, "enviado-tal-e-qual")
        self.assertGreaterEqual(sem, 90.0)

    def test_enviado_sem_corpo_legivel_fica_por_medir(self) -> None:
        """Era isto que produzia as cinco linhas com semelhança 0,0 de agosto:
        consta como enviado, o corpo vem vazio, e gravava-se "editado". Sem
        texto não há medição -- fica por medir e volta na corrida seguinte."""
        self._semear("<a@x>", "texto original", "D1")
        graph = GraphFalso(
            detalhe_rascunho={"sentDateTime": "2026-08-27T10:00:00Z",
                              "body": {"content": ""}},
            pedir_respostas={"conversationId": {"value": []}},
        )
        fechar_ciclo(graph, cfg(), self.con, 0)
        self.assertEqual(self._resultado("<a@x>"), (None, None))

    def test_remedir_reavalia_os_ja_marcados_apagados(self) -> None:
        """Sem --remedir, os "apagado" são finais e nunca mais são olhados --
        incluindo os que foram classificados antes de existir a procura no
        fio."""
        corpo = "Boa tarde,\n\nO seu artigo já foi enviado.\n\nCumprimentos,\nA Loja"
        self._semear("<a@x>", corpo, "D1")
        self.con.execute("UPDATE processados SET resultado_estado = 'apagado' "
                         "WHERE message_id = '<a@x>'")
        self.con.commit()
        graph = GraphFalso(detalhe_rascunho=None, pedir_respostas={
            "internetMessageId": {"value": [{
                "id": "AAMk-1", "internetMessageId": "<a@x>",
                "conversationId": "conv-1",
                "receivedDateTime": "2026-08-27T09:00:00Z",
                "from": {"emailAddress": {"address": "cliente@gmail.com"}},
            }]},
            "conversationId": {"value": [{
                "receivedDateTime": "2026-08-27T10:00:00Z",
                "from": {"emailAddress": {"address": CAIXA}},
                "body": {"content": f"<p>{corpo}</p>"},
            }]},
        })
        fechar_ciclo(graph, cfg(), self.con, 0)
        self.assertEqual(graph.chamadas, [])       # continua a ser final
        fechar_ciclo(graph, cfg(), self.con, 0, remedir=True)
        self.assertEqual(self._resultado("<a@x>")[0], "enviado-tal-e-qual")


class NotaInternaNoCicloDeAprendizagem(unittest.TestCase):
    """A nota é interface para o lojista, não resposta ao cliente: não pode
    entrar no que o aprender.py aprende como estilo da loja, nem contar como
    edição no --fechar-ciclo, nem aparecer nas métricas como resposta escrita.

    O caso que obriga a isto é banal: o lojista envia um rascunho parcial sem
    apagar a nota. Sem remover_nota_interna(), o texto da própria automação
    voltava pelo fio como se fosse texto dele.
    """

    _CORPO = "Boa tarde,\n\nAs entregas demoram 24 a 48 horas.\n\nCumprimentos,\nA Loja"

    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)

    def _enviado_com_nota(self) -> str:
        """O HTML de um rascunho parcial que foi enviado tal e qual, nota
        incluída -- exatamente o que criar_rascunho() põe na caixa."""
        nota = montar_nota_interna(
            {"categoria": "JULGAMENTO_HUMANO"}, "71910",
            por_responder="pediu também um desconto por fidelidade")
        return para_html(self._CORPO) + nota_interna_html(nota)

    # --- remover_nota_interna() -------------------------------------------

    def test_ida_e_volta_devolve_exatamente_o_texto_do_cliente(self) -> None:
        texto = cortar_citacao(para_texto(self._enviado_com_nota()))
        self.assertIn(NOTA_INTERNA_CABECALHO, texto)
        self.assertEqual(remover_nota_interna(texto), self._CORPO)

    def test_texto_sem_nota_fica_intacto(self) -> None:
        self.assertEqual(remover_nota_interna(self._CORPO), self._CORPO)
        self.assertEqual(remover_nota_interna(""), "")

    def test_nota_sozinha_nao_deixa_resto_nenhum(self) -> None:
        """O caso só-nota: o rascunho não tem resposta nenhuma lá dentro."""
        nota = montar_nota_interna({"categoria": "LACUNA_DE_CONHECIMENTO"}, None)
        texto = cortar_citacao(para_texto(nota_interna_html(nota)))
        self.assertEqual(remover_nota_interna(texto), "")

    def test_nota_truncada_sem_rodape_e_cortada_na_mesma(self) -> None:
        """Meio apagada à mão antes de enviar: o que sobra continua a ser
        texto da automação e não pode passar por texto do lojista."""
        texto = self._CORPO + "\n\n" + NOTA_INTERNA_CABECALHO + "\n\nMotivo: seja o que for"
        self.assertEqual(remover_nota_interna(texto), self._CORPO)

    # --- medir_deriva.py ---------------------------------------------------

    def _graph_com_resposta(self, html_resposta: str) -> GraphFalso:
        return GraphFalso(detalhe_rascunho=None, pedir_respostas={
            "internetMessageId": {"value": [{
                "id": "AAMk-1", "internetMessageId": "<a@x>",
                "conversationId": "conv-1",
                "receivedDateTime": "2026-09-16T09:00:00Z",
                "from": {"emailAddress": {"address": "cliente@gmail.com"}},
            }]},
            "conversationId": {"value": [{
                "receivedDateTime": "2026-09-16T10:00:00Z",
                "from": {"emailAddress": {"address": CAIXA}},
                "body": {"content": html_resposta},
            }]},
        })

    def test_parcial_enviado_com_a_nota_conta_como_tal_e_qual(self) -> None:
        """Sem a limpeza, a nota fazia a semelhança cair e o rascunho ficava
        eternamente como "enviado-editado" -- uma deriva que não existiu."""
        registar(self.con, msg(message_id="<a@x>"), "rascunhar", "sabia responder",
                 self._CORPO, rascunho_id="D1", nota_interna_texto="nota qualquer")
        graph = self._graph_com_resposta(self._enviado_com_nota())
        fechar_ciclo(graph, cfg(), self.con, 0)
        estado, sem = self.con.execute(
            "SELECT resultado_estado, resultado_semelhanca FROM processados "
            "WHERE message_id = '<a@x>'").fetchone()
        self.assertEqual(estado, "enviado-tal-e-qual")
        self.assertGreaterEqual(sem, 90.0)

    def test_nota_no_proprio_rascunho_tambem_e_ignorada(self) -> None:
        """A outra fonte do --fechar-ciclo: o rascunho pelo seu próprio id."""
        registar(self.con, msg(message_id="<a@x>"), "rascunhar", "sabia responder",
                 self._CORPO, rascunho_id="D1", nota_interna_texto="nota qualquer")
        graph = GraphFalso(detalhe_rascunho={
            "sentDateTime": "2026-09-16T10:00:00Z",
            "body": {"content": self._enviado_com_nota()},
        })
        fechar_ciclo(graph, cfg(), self.con, 0)
        self.assertEqual(self.con.execute(
            "SELECT resultado_estado FROM processados WHERE message_id = '<a@x>'"
        ).fetchone()[0], "enviado-tal-e-qual")

    def test_so_nota_nunca_e_verificado_pelo_fecho_de_ciclo(self) -> None:
        """O id do rascunho só-nota vive em nota_interna_id, nunca em
        rascunho_id -- é o que o mantém fora desta medição, porque não há
        resposta preparada nenhuma para medir."""
        registar(self.con, msg(message_id="<a@x>"), "escalar", "não está na base", "",
                 nota_interna_texto="texto da nota", nota_interna_id="AAMk-nota")
        graph = GraphFalso(detalhe_rascunho=None)
        fechar_ciclo(graph, cfg(), self.con, 0)
        self.assertEqual(graph.chamadas, [])
        self.assertIsNone(self.con.execute(
            "SELECT resultado_estado FROM processados WHERE message_id = '<a@x>'"
        ).fetchone()[0])

    # --- aprender.py -------------------------------------------------------

    def test_aprender_nao_ve_a_nota_como_texto_do_lojista(self) -> None:
        """recolher() compara `corpo` (só o texto do cliente) com a resposta
        real já sem nota: um envio sem apagar a nota não é uma divergência."""
        registar(self.con, msg(message_id="<a@x>"), "rascunhar", "sabia responder",
                 self._CORPO, rascunho_id="D1", nota_interna_texto="nota qualquer")
        graph = self._graph_com_resposta(self._enviado_com_nota())
        self.assertEqual(recolher(graph, cfg(), self.con, tudo=True), [])

    def test_aprender_ignora_por_completo_o_caso_so_nota(self) -> None:
        """`corpo` vazio: não havia resposta ao cliente de que o lojista
        pudesse divergir, e a nota vive noutra coluna."""
        registar(self.con, msg(message_id="<a@x>"), "escalar", "não está na base", "",
                 nota_interna_texto="texto da nota", nota_interna_id="AAMk-nota")
        graph = self._graph_com_resposta("<p>Respondi eu à mão.</p>")
        self.assertEqual(recolher(graph, cfg(), self.con, tudo=True), [])
        self.assertEqual(graph.chamadas, [])

    # --- metricas.py -------------------------------------------------------

    def _metricas(self) -> str:
        with patch.object(metricas.a, "carregar_config", lambda _: cfg(db=self.db)), \
                contextlib.redirect_stdout(io.StringIO()) as saida:
            metricas.main(["--tudo"])
        return saida.getvalue()

    def test_so_nota_nao_conta_como_escalado_com_resposta_escrita(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.db = Path(pasta.name) / "m.db"
        con = abrir_db(self.db)
        registar(con, msg(message_id="<com@x>"), "escalar", "x",
                 "Boa tarde, vamos verificar.", categoria="ACAO_SOBRE_ENCOMENDA")
        registar(con, msg(message_id="<nota@x>"), "escalar", "x", "",
                 categoria="LACUNA_DE_CONHECIMENTO",
                 nota_interna_texto="texto da nota", nota_interna_id="AAMk-nota")
        con.close()
        saida = self._metricas()
        self.assertIn("1 de 2 escalado(s) já trazem resposta escrita", saida)
        self.assertIn("1 de 1 escalado(s) sem resposta têm rascunho só com nota", saida)

    def test_parcial_com_nota_conta_como_rascunho_com_resposta(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.db = Path(pasta.name) / "m.db"
        con = abrir_db(self.db)
        registar(con, msg(message_id="<p@x>"), "rascunhar", "x", self._CORPO,
                 rascunho_id="D1", por_responder="um desconto",
                 nota_interna_texto="texto da nota")
        con.close()
        saida = self._metricas()
        self.assertIn("1 de 1 rascunho(s) levaram nota interna", saida)


class FalhasSeguidas(unittest.TestCase):
    """A deteção de paragem total. Sem isto, uma avaria que impede TODAS as
    respostas (saldo esgotado, chave inválida) saía com código 0 e o alerta
    do systemd nunca disparava -- visto em produção a 30/08/2026."""

    def test_passagem_que_produziu_algo_poe_a_zero(self) -> None:
        self.assertEqual(falhas_seguidas({"rascunhado": 1}, 5), 0)
        self.assertEqual(falhas_seguidas({"escalado": 1}, 5), 0)
        self.assertEqual(falhas_seguidas({"rascunhado-parcial": 1}, 5), 0)

    def test_produzir_algo_conta_mesmo_havendo_falhas(self) -> None:
        """Uma falha isolada no meio de um lote que correu bem não é avaria."""
        self.assertEqual(falhas_seguidas({"escalado": 2, "falhado": 1}, 2), 0)

    def test_so_falhas_incrementa(self) -> None:
        self.assertEqual(falhas_seguidas({"falhado": 1}, 0), 1)
        self.assertEqual(falhas_seguidas({"falhado": 1, "repetido": 1}, 1), 2)

    def test_lote_que_nem_chega_ao_modelo_nao_mexe_no_contador(self) -> None:
        """Só newsletters: a triagem descarta-as antes do modelo, por isso a
        passagem não diz nada sobre a saúde da API. Zerar aqui esconderia uma
        avaria a decorrer; incrementar inventaria uma que não se viu."""
        self.assertEqual(falhas_seguidas({"saltado": 3}, 2), 2)
        self.assertEqual(falhas_seguidas({"repetido": 1}, 2), 2)
        self.assertEqual(falhas_seguidas({}, 0), 0)

    def test_alerta_so_ao_cruzar_o_limite(self) -> None:
        self.assertFalse(deve_alertar(0))
        self.assertFalse(deve_alertar(FALHAS_SEGUIDAS_PARA_ALERTA - 1))
        self.assertTrue(deve_alertar(FALHAS_SEGUIDAS_PARA_ALERTA))

    def test_nao_repete_o_alerta_a_cada_passagem(self) -> None:
        """Uma avaria de horas não deve encher o telemóvel de quem a recebe."""
        seguintes = range(FALHAS_SEGUIDAS_PARA_ALERTA + 1, PASSAGENS_ENTRE_AVISOS)
        self.assertFalse(any(deve_alertar(n) for n in seguintes))

    def test_repete_de_hora_a_hora(self) -> None:
        self.assertTrue(deve_alertar(PASSAGENS_ENTRE_AVISOS))
        self.assertTrue(deve_alertar(PASSAGENS_ENTRE_AVISOS * 2))

    def test_o_caso_real_de_30_08(self) -> None:
        """A forma exata das passagens do dia em que o saldo se esgotou:
        'vistos=2 repetido=1 falhado=1', repetida passagem após passagem."""
        contagem = {"repetido": 1, "falhado": 1}
        n = 0
        alertas = []
        for _ in range(5):
            n = falhas_seguidas(contagem, n)
            alertas.append(deve_alertar(n))
        self.assertEqual(alertas, [False, False, True, False, False])


class CustoEstimado(unittest.TestCase):
    """A aritmética de custo. Não é faturação -- serve para comparar antes e
    depois de uma alteração sem esperar pela fatura mensal."""

    def test_leitura_de_cache_custa_um_decimo_da_entrada(self) -> None:
        """É a razão de ser do TTL de 1 hora: ler o prefixo em vez de o
        reescrever."""
        so_leitura = custo_estimado("claude-sonnet-5", {"cache_leitura": 1_000_000})
        so_entrada = custo_estimado("claude-sonnet-5", {"entrada": 1_000_000})
        self.assertAlmostEqual(so_leitura, so_entrada * 0.1, places=6)

    def test_escrita_de_cache_custa_o_dobro_da_entrada(self) -> None:
        so_escrita = custo_estimado("claude-sonnet-5", {"cache_escrita": 1_000_000})
        so_entrada = custo_estimado("claude-sonnet-5", {"entrada": 1_000_000})
        self.assertAlmostEqual(so_escrita, so_entrada * 2.0, places=6)

    def test_soma_todas_as_componentes(self) -> None:
        c = custo_estimado("claude-sonnet-5", {
            "entrada": 1_000_000, "saida": 1_000_000,
            "cache_escrita": 1_000_000, "cache_leitura": 1_000_000,
        })
        # 2 (entrada) + 10 (saída) + 4 (escrita 2x) + 0,20 (leitura 0,1x)
        self.assertAlmostEqual(c, 16.20, places=4)

    def test_modelo_desconhecido_devolve_zero_em_vez_de_inventar(self) -> None:
        self.assertEqual(custo_estimado("modelo-que-nao-existe", {"entrada": 999}), 0.0)

    def test_uso_vazio_nao_rebenta(self) -> None:
        self.assertEqual(custo_estimado("claude-sonnet-5", {}), 0.0)

    def test_haiku_e_mais_barato_que_sonnet_no_mesmo_uso(self) -> None:
        uso = {"entrada": 100_000, "saida": 10_000}
        self.assertLess(
            custo_estimado("claude-haiku-4-5", uso),
            custo_estimado("claude-sonnet-5", uso),
        )


class RegistoDeCusto(unittest.TestCase):
    """O custo tem de chegar ao registo, senão não há como medir nada."""

    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)

    def _custo(self, message_id: str) -> tuple:
        return self.con.execute(
            "SELECT modelo, tokens_entrada, tokens_saida, tokens_cache_escrita, "
            "tokens_cache_leitura, chamadas_modelo, custo_estimado "
            "FROM processados WHERE message_id = ?", (message_id,)
        ).fetchone()

    def test_saltado_pela_triagem_fica_a_zero(self) -> None:
        """Um email descartado pela triagem não chega ao modelo -- zero é o
        valor certo, não um valor em falta."""
        m = msg(de="newsletter@x.com")
        registar(self.con, m, "saltar", "remetente-automatico:newsletter", "")
        modelo, entrada, saida, esc, leit, chamadas, custo = self._custo(m["message_id"])
        self.assertEqual((entrada, saida, esc, leit, chamadas), (0, 0, 0, 0, 0))
        self.assertEqual(custo, 0.0)

    def _latencia(self, message_id: str) -> int | None:
        return self.con.execute(
            "SELECT latencia_ms FROM processados WHERE message_id = ?", (message_id,)
        ).fetchone()[0]

    def test_latencia_da_chamada_fica_gravada(self) -> None:
        """Era a lacuna de observabilidade mais óbvia: sabia-se o que cada
        email custava em dinheiro, não em tempo."""
        m = msg()
        registar(self.con, m, "rascunhar", "sabia responder", "Olá,",
                 modelo="claude-sonnet-5",
                 uso={"entrada": 500, "saida": 300, "cache_escrita": 0,
                      "cache_leitura": 29_000, "chamadas": 1, "latencia_ms": 5340})
        self.assertEqual(self._latencia(m["message_id"]), 5340)

    def test_uso_sem_latencia_grava_zero_e_nao_rebenta(self) -> None:
        """Os registos anteriores a 03/09/2026 não têm o campo, e há
        chamadores (medir_deriva, reprocessar) que constroem o `uso` à mão."""
        m = msg()
        registar(self.con, m, "rascunhar", "x", "Olá,", modelo="claude-sonnet-5",
                 uso={"entrada": 1, "saida": 1, "cache_escrita": 0,
                      "cache_leitura": 0, "chamadas": 1})
        self.assertEqual(self._latencia(m["message_id"]), 0)

    def test_uso_reportado_pela_api_fica_gravado(self) -> None:
        m = msg()
        registar(self.con, m, "rascunhar", "sabia responder", "Olá,", modelo="claude-sonnet-5",
                 uso={"entrada": 500, "saida": 300, "cache_escrita": 0,
                      "cache_leitura": 29_000, "chamadas": 1})
        modelo, entrada, saida, esc, leit, chamadas, custo = self._custo(m["message_id"])
        self.assertEqual(modelo, "claude-sonnet-5")
        self.assertEqual((entrada, saida, esc, leit, chamadas), (500, 300, 0, 29_000, 1))
        self.assertGreater(custo, 0)

    def test_email_com_cache_quente_custa_menos_que_com_cache_fria(self) -> None:
        """A comparação que justifica o TTL de 1 hora, no próprio registo."""
        quente = msg(message_id="<quente@x>")
        registar(self.con, quente, "rascunhar", "x", "corpo", modelo="claude-sonnet-5",
                 uso={"entrada": 500, "saida": 300, "cache_escrita": 0,
                      "cache_leitura": 29_000, "chamadas": 1})
        fria = msg(message_id="<fria@x>")
        registar(self.con, fria, "rascunhar", "x", "corpo", modelo="claude-sonnet-5",
                 uso={"entrada": 500, "saida": 300, "cache_escrita": 29_000,
                      "cache_leitura": 0, "chamadas": 1})
        self.assertLess(self._custo("<quente@x>")[6], self._custo("<fria@x>")[6])

    def test_processar_grava_o_uso_que_o_cliente_reportou(self) -> None:
        """Ponta a ponta: o que a API reporta em usage tem de chegar ao
        registo por si só, sem ninguém o copiar à mão."""
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        cliente = ClienteFalso({"acao": "saltar", "motivo": "x", "corpo": "",
                                "categoria": "OUTRO"})
        m = msg()
        processar(m, cfg(), GraphFalso(), ShopifyFalsa(), self.con, cliente,
                  "prompt", BLOQUEADOS)
        modelo, _e, _s, _esc, _l, chamadas, _c = self._custo(m["message_id"])
        self.assertEqual(modelo, "claude-sonnet-5")
        self.assertEqual(chamadas, 1)  # o ClienteFalso não traz usage, mas contou a chamada


class CompararGravado(unittest.TestCase):
    """medir_deriva.py --comparar-gravado -- o corpo tal como foi escrito na
    altura, nunca regenerado, contra a resposta real. Não chama o Claude."""

    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)

    def _semear(self, message_id: str, corpo: str, acao: str = "rascunhar") -> None:
        m = msg(message_id=message_id)
        registar(self.con, m, acao, "sabia responder", corpo)

    def _correr(self, graph, incluir_escalados=False, limite=0, so_numero=True) -> str:
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            comparar_gravado(graph, cfg(), self.con, incluir_escalados, limite, so_numero)
        return saida.getvalue()

    def _msg_falsa(self, message_id: str, conversation_id: str, recebido: str) -> dict:
        return {
            "id": "AAMk-1", "internetMessageId": message_id,
            "conversationId": conversation_id, "subject": "Duvida",
            "from": {"emailAddress": {"address": "cliente@gmail.com"}},
            "receivedDateTime": recebido,
        }

    def _resposta_loja(self, recebido: str, corpo_html: str) -> dict:
        return {"value": [{
            "from": {"emailAddress": {"address": CAIXA}},
            "receivedDateTime": recebido,
            "body": {"content": corpo_html},
        }]}

    def test_compara_corpo_gravado_com_resposta_real(self) -> None:
        self._semear("<a@x>", "Texto que a IA escreveu.")
        graph = GraphFalso(pedir_respostas={
            "<a@x>": {"value": [self._msg_falsa("<a@x>", "conv-1", "2026-08-20T10:00:00Z")]},
            "conv-1": self._resposta_loja(
                "2026-08-20T15:00:00Z", "<p>Texto que a IA escreveu.</p>"
            ),
        })
        saida = self._correr(graph)
        self.assertIn("1 email(is) com resposta real", saida)
        self.assertIn("100%", saida)

    def test_resposta_editada_da_semelhanca_baixa(self) -> None:
        self._semear("<a@x>", "Texto original da IA, bem diferente.")
        graph = GraphFalso(pedir_respostas={
            "<a@x>": {"value": [self._msg_falsa("<a@x>", "conv-1", "2026-08-20T10:00:00Z")]},
            "conv-1": self._resposta_loja(
                "2026-08-20T15:00:00Z", "<p>Resposta totalmente reescrita pelo lojista.</p>"
            ),
        })
        saida = self._correr(graph)
        self.assertNotIn("100%", saida)

    def test_mostra_o_texto_quando_nao_e_so_numero(self) -> None:
        self._semear("<a@x>", "Texto original.")
        graph = GraphFalso(pedir_respostas={
            "<a@x>": {"value": [self._msg_falsa("<a@x>", "conv-1", "2026-08-20T10:00:00Z")]},
            "conv-1": self._resposta_loja("2026-08-20T15:00:00Z", "<p>Texto original.</p>"),
        })
        saida = self._correr(graph, so_numero=False)
        self.assertIn("[O QUE A IA ESCREVEU NA ALTURA]", saida)
        self.assertIn("[O QUE FOI REALMENTE ENVIADO]", saida)

    def test_sem_resposta_ainda_visivel_nao_entra_na_comparacao(self) -> None:
        self._semear("<a@x>", "Texto.")
        graph = GraphFalso(pedir_respostas={
            "<a@x>": {"value": [self._msg_falsa("<a@x>", "conv-1", "2026-08-20T10:00:00Z")]},
            "conv-1": {"value": []},
        })
        saida = self._correr(graph)
        self.assertIn("0 email(is) com resposta real", saida)
        self.assertIn("1 sem resposta ainda visível", saida)

    def test_escalados_de_fora_por_omissao(self) -> None:
        self._semear("<a@x>", "Texto rascunhado.", acao="rascunhar")
        self._semear("<b@x>", "Resumo do dossiê.", acao="escalar")
        graph = GraphFalso(pedir_respostas={
            "<a@x>": {"value": [self._msg_falsa("<a@x>", "conv-1", "2026-08-20T10:00:00Z")]},
            "conv-1": self._resposta_loja("2026-08-20T15:00:00Z", "<p>Texto rascunhado.</p>"),
        })
        saida = self._correr(graph)
        self.assertIn("1 email(is) com resposta real", saida)

    def test_sem_nenhum_email_gravado_sai_com_erro(self) -> None:
        graph = GraphFalso()
        with self.assertRaises(SystemExit):
            comparar_gravado(graph, cfg(), self.con, False, 0, True)


class AnalisarBase(unittest.TestCase):
    """verificar_kb.py: só a parte que não precisa de rede -- montar o pedido
    e interpretar a resposta. Confirmar se o Claude acha mesmo boas
    contradições exige uma chamada real, fora do que testes automáticos
    cobrem."""

    def test_sem_contradicoes_devolve_lista_vazia(self) -> None:
        cliente = ClienteFalso({"contradicoes": []})
        self.assertEqual(analisar_base(cliente, cfg(), "# base\nregra unica"), [])

    def test_contradicoes_chegam_tal_e_qual(self) -> None:
        achado = {"contradicoes": [
            {"documentos": "a.md > X e b.md > Y", "descricao": "dizem coisas diferentes",
             "gravidade": "alta"},
        ]}
        cliente = ClienteFalso(achado)
        resultado = analisar_base(cliente, cfg(), "# base")
        self.assertEqual(resultado, achado["contradicoes"])

    def test_pedido_leva_a_base_inteira_no_conteudo(self) -> None:
        cliente = ClienteFalso({"contradicoes": []})
        analisar_base(cliente, cfg(), "REGRA-MUITO-ESPECIFICA-DE-TESTE")
        self.assertIn("REGRA-MUITO-ESPECIFICA-DE-TESTE",
                       cliente.pedidos[0]["messages"][0]["content"])


class Etiquetas(unittest.TestCase):
    """As etiquetas que o lojista vê na lista de mensagens do Outlook.

    Existem porque, sem elas, todos os casos escalados chegam com a mesma
    marca e não há por onde decidir qual abrir primeiro.
    """

    def test_traduz_a_categoria_para_o_que_ha_a_fazer(self) -> None:
        """"ACAO_SOBRE_ENCOMENDA" não diz nada a quem não escreveu o código."""
        self.assertEqual(etiquetas("ACAO_SOBRE_ENCOMENDA", "nao"),
                         ("Ação na encomenda",))
        self.assertEqual(etiquetas("COMPROMISSO_ANTERIOR", "nao"), ("Já prometido",))

    def test_urgente_acresce_a_do_tipo(self) -> None:
        self.assertEqual(etiquetas("JULGAMENTO_HUMANO", "sim"),
                         ("Decisão", "Urgente"))

    def test_urgente_aceita_o_que_o_modelo_costuma_devolver(self) -> None:
        """O campo é texto livre: o modelo pode responder "sim", "Alto" ou
        "ALTA". Só estes contam como urgente."""
        for valor in ("sim", "SIM", " Sim ", "alto", "alta"):
            self.assertIn(ETIQUETA_URGENTE, etiquetas("JULGAMENTO_HUMANO", valor),
                          f"{valor!r} devia contar como urgente")

    def test_qualquer_outra_coisa_nao_e_urgente(self) -> None:
        """Na dúvida, não urgente: uma etiqueta que aparece de mais deixa de
        querer dizer alguma coisa."""
        for valor in ("", "nao", "não", "medio", "baixo", "talvez", "true"):
            self.assertNotIn(ETIQUETA_URGENTE, etiquetas("JULGAMENTO_HUMANO", valor),
                             f"{valor!r} não devia contar como urgente")

    def test_urgente_sobrevive_a_texto_colado_pelo_modelo(self) -> None:
        """Casos reais de producao, setembro de 2026: oito de trinta respostas
        trouxeram texto colado ao "sim", e a comparacao exata deixava cair a
        etiqueta em silencio -- incluindo na #71868, uma queixa de demora ja
        escalada duas vezes."""
        for valor in ("sim - já escreveu 5 vezes e a loja repetiu a promessa",
                      "sim, cliente já perguntou pelo mesmo assunto",
                      "sim compromisso_tipo=reembolso",
                      "sim','compromisso_tipo\":",
                      "sim" + chr(10) + "mais texto"):
            self.assertIn(ETIQUETA_URGENTE, etiquetas("JULGAMENTO_HUMANO", valor),
                          f"{valor!r} devia contar como urgente")

    def test_nao_com_texto_colado_continua_a_nao_ser_urgente(self) -> None:
        for valor in ("nao Não aplicável, mas obrigatório: colocando nao",
                      "nao is o_", "naoic no wait, need to check schema"):
            self.assertNotIn(ETIQUETA_URGENTE, etiquetas("JULGAMENTO_HUMANO", valor),
                             f"{valor!r} não devia contar como urgente")

    def test_outro_nao_gera_etiqueta(self) -> None:
        """Uma etiqueta a dizer "outro" não ajuda a decidir nada."""
        self.assertEqual(etiquetas("OUTRO", "nao"), ())

    def test_outro_urgente_leva_so_a_de_urgencia(self) -> None:
        self.assertEqual(etiquetas("OUTRO", "sim"), (ETIQUETA_URGENTE,))

    def test_categoria_desconhecida_nao_rebenta(self) -> None:
        self.assertEqual(etiquetas("CATEGORIA_QUE_NAO_EXISTE", "nao"), ())

    def test_todas_as_categorias_reais_tem_traducao(self) -> None:
        """Menos "OUTRO", que é deliberadamente omitida."""
        sem_traducao = [c for c in CATEGORIAS if c != "OUTRO" and c not in ETIQUETAS]
        self.assertEqual(sem_traducao, [])

    def test_urgente_sobrevive_a_texto_colado_sem_separador(self) -> None:
        """C-4. Os que a primeira palavra sozinha não apanhava: vinham colados
        ao "sim", sem espaço nem pontuação, e a primeira palavra era "simed" ou
        "simdois". Casos reais do registo de produção de 01 a 13/09/2026 -- dos
        71 campos degenerados, estes cinco perdiam a etiqueta em silêncio."""
        for valor in ("simed,",
                      "simdois compromissos_tipo... ignore this line will fix below",
                      "simdade... na verdade nao",
                      "simagosado intervaloutolook_a_confirmar",
                      "sim2Fbcompromisso_tipo=outro&compromisso_descricao=teste"):
            self.assertIn(ETIQUETA_URGENTE, etiquetas("JULGAMENTO_HUMANO", valor),
                          f"{valor!r} devia contar como urgente")

    def test_nao_colado_sem_separador_continua_a_nao_ser_urgente(self) -> None:
        """A outra metade dos mesmos casos: ler o prefixo não pode transformar
        um "nao" degenerado num urgente."""
        for valor in ("naoumas ai que ta", "naoicao Falso", "naoherou omitir omitida",
                      "naodcompromisso_tipo:outro", "nao_nao_placeholder",
                      "nao11ho, ficando pendente esta decisão para revisão humana"):
            self.assertNotIn(ETIQUETA_URGENTE, etiquetas("JULGAMENTO_HUMANO", valor),
                             f"{valor!r} não devia contar como urgente")

    def test_nenhuma_etiqueta_e_longa_de_mais(self) -> None:
        """Numa linha do Outlook com três etiquetas, o que é comprido corta."""
        for nome in [*ETIQUETAS.values(), ETIQUETA_URGENTE, ETIQUETA_SEGUIMENTO]:
            self.assertLessEqual(len(nome), 20, nome)


class CampoDegeneradoNoFimDoEsquema(unittest.TestCase):
    """C-4. A saída estruturada obriga a escrever os campos pela ordem do
    esquema. Quando essa ordem não é a que o prompt descreve, o modelo chega ao
    último campo ainda a achar que lhe faltam campos -- e escreve-os lá dentro,
    porque a gramática já não o deixa abrir outra chave. Medido sobre o registo
    de produção de 01 a 13/09/2026: 71 de 711 respostas (10%) trouxeram o
    "urgencia" corrompido, e era sempre o último campo do esquema.
    """

    _ULTIMOS_DO_PROMPT = ("compromisso_tipo", "compromisso_descricao",
                          "compromisso_estado", "compromisso_data")

    def test_urgencia_deixou_de_ser_a_ultima_propriedade(self) -> None:
        """A causa reproduzida: com "urgencia" no fim, era nele que aterrava o
        que o modelo ainda quisesse escrever."""
        self.assertNotEqual(list(ESQUEMA_NUCLEO["properties"])[-1], "urgencia")

    def test_os_compromissos_ficam_no_fim_como_no_prompt(self) -> None:
        """O prompt descreve-os na última secção antes dos exemplos, e era
        isso que o modelo tentava escrever a seguir à urgência. As duas ordens
        têm de coincidir."""
        self.assertEqual(tuple(ESQUEMA_NUCLEO["properties"])[-4:], self._ULTIMOS_DO_PROMPT)
        propriedades = list(ESQUEMA_NUCLEO["properties"])
        self.assertLess(propriedades.index("urgencia"), propriedades.index("compromisso_tipo"))

    def test_o_esquema_continua_com_doze_propriedades(self) -> None:
        """A curva medida a 01/09/2026 (ver a nota acima de ESQUEMA_NUCLEO):
        11 propriedades dão 5,7 s, 12 dão 10,7 s e 13 dão 12,8 s, em todos os
        emails. Reordenar é de graça; acrescentar um campo não é, e não pode
        acontecer por distração -- tem de ser uma decisão com estes números à
        frente."""
        self.assertEqual(len(ESQUEMA_NUCLEO["properties"]), 12)

    def test_nenhum_campo_se_perdeu_na_reordenacao(self) -> None:
        """Um campo que desaparecesse daqui deixaria de ser pedido ao modelo e
        o rascunho saía sem ele, em silêncio."""
        self.assertEqual(set(ESQUEMA_NUCLEO["properties"]), {
            "acao", "motivo", "corpo", "categoria", "lacuna_tema", "lacuna_em_falta",
            "por_responder", "urgencia", *self._ULTIMOS_DO_PROMPT,
        })
        self.assertEqual(ESQUEMA_NUCLEO["required"],
                         ["acao", "motivo", "corpo", "categoria"])

    def test_corta_o_campo_seguinte_escrito_por_dentro(self) -> None:
        """Formas reais observadas no registo: JSON, pares chave=valor e dois
        pontos. Todas começam pelo nome de uma propriedade do esquema."""
        for valor, esperado in (
            ('2026-09-17","compromisso_estado":"pendente"}', "2026-09-17"),
            ("2026-09-08 compromisso_tipo=reembolso", "2026-09-08"),
            ("2026-09-08','compromisso_tipo':", "2026-09-08"),
            ("até sexta-feira, por_responder: nada", "até sexta-feira"),
        ):
            self.assertEqual(sem_fuga_de_esquema(valor), esperado, valor)

    def test_nao_mexe_num_valor_limpo(self) -> None:
        """O corte não pode comer texto legítimo: em produção este campo traz
        datas ISO, e o prompt admite também um prazo escrito por palavras."""
        for valor in ("", "2026-09-17", "até 15 de setembro", "sexta-feira"):
            self.assertEqual(sem_fuga_de_esquema(valor), valor, valor)


class SeguimentoDeCaso(unittest.TestCase):
    """C-1. Metade dos escalamentos do mês eram o mesmo fio a voltar -- 213 de
    411, 147 deles nas 24 horas seguintes ao anterior. Continuam a escalar,
    porque cada email novo precisa mesmo de uma pessoa; o que faltava era o
    lojista poder ver na lista que não era um caso novo.
    """

    def setUp(self) -> None:
        pasta = TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.con = abrir_db(Path(pasta.name) / "t.db")
        self.addCleanup(self.con.close)

    def _antes(self, acao: str = "escalar", categoria: str = "COMPROMISSO_ANTERIOR",
               confianca: str = "exata", message_id: str = "<antes@mail>") -> None:
        registar(self.con, msg(message_id=message_id), acao, "primeiro pedido", "texto",
                 categoria=categoria, confianca_encomenda=confianca)

    def _agora(self, categoria: str = "COMPROMISSO_ANTERIOR",
               confianca: str = "exata", conversation_id: str = "conv-1") -> bool:
        return seguimento_do_fio(self.con, conversation_id, "<agora@mail>",
                                 categoria, confianca)

    def test_fio_ja_escalado_com_o_mesmo_pedido_e_seguimento(self) -> None:
        self._antes()
        self.assertTrue(self._agora())

    def test_primeiro_escalamento_do_fio_nao_e_seguimento(self) -> None:
        self.assertFalse(self._agora())

    def test_fio_so_com_rascunhos_anteriores_nao_e_seguimento(self) -> None:
        """Um fio onde o assistente já respondeu sozinho não é um caso na pilha
        do lojista -- este é o primeiro escalamento."""
        self._antes(acao="rascunhar")
        self.assertFalse(self._agora())

    def test_mudanca_de_categoria_nao_e_seguimento(self) -> None:
        """O cliente que perguntava pelo estado de uma promessa e passa a
        invocar direitos legais mudou o pedido. Marcar isso como "mais do
        mesmo" fá-lo-ia descer na fila."""
        self._antes(categoria="COMPROMISSO_ANTERIOR")
        self.assertFalse(self._agora(categoria="JULGAMENTO_HUMANO"))

    def test_dados_de_encomenda_novos_nao_sao_seguimento(self) -> None:
        """O escalamento anterior não tinha encomenda confirmada e este tem: o
        cliente deu finalmente o número, ou a identidade ficou provada."""
        self._antes(confianca="nenhuma")
        self.assertFalse(self._agora(confianca="exata"))
        self._antes(confianca="media", message_id="<antes2@mail>")
        self.assertFalse(self._agora(confianca="alta"))

    def test_continuar_sem_dados_de_encomenda_e_seguimento(self) -> None:
        """Os dois sem dados: nada de novo chegou."""
        self._antes(confianca="nenhuma")
        self.assertTrue(self._agora(confianca="nenhuma"))

    def test_perder_dados_de_encomenda_continua_a_ser_seguimento(self) -> None:
        """Só a chegada de dados novos quebra o seguimento. O contrário -- o
        cliente escrever outra vez sem repetir o número -- é a repetição
        típica."""
        self._antes(confianca="exata")
        self.assertTrue(self._agora(confianca="nenhuma"))

    def test_outro_fio_nao_conta(self) -> None:
        self._antes()
        self.assertFalse(self._agora(conversation_id="conv-2"))

    def test_sem_conversa_nao_e_seguimento(self) -> None:
        """Sem conversation_id não há fio a que pertencer."""
        self._antes()
        self.assertFalse(self._agora(conversation_id=""))

    def test_o_proprio_email_nao_conta_como_anterior(self) -> None:
        """registar() é um INSERT OR REPLACE: um email reprocessado já está na
        tabela e não pode ser o seu próprio escalamento anterior."""
        self._antes(message_id="<agora@mail>")
        self.assertFalse(self._agora())

    def test_etiqueta_acresce_as_outras_sem_as_substituir(self) -> None:
        """Não é uma decisão diferente: o tipo de caso e a urgência continuam
        lá, e continua a ser um caso para uma pessoa."""
        self.assertEqual(etiquetas("COMPROMISSO_ANTERIOR", "nao", True),
                         ("Já prometido", ETIQUETA_SEGUIMENTO))
        self.assertEqual(etiquetas("JULGAMENTO_HUMANO", "sim", True),
                         ("Decisão", ETIQUETA_URGENTE, ETIQUETA_SEGUIMENTO))

    def test_sem_seguimento_as_etiquetas_nao_mudam(self) -> None:
        self.assertEqual(etiquetas("COMPROMISSO_ANTERIOR", "nao"), ("Já prometido",))


class MarcarVarias(unittest.TestCase):
    """O PATCH das categorias manda a lista inteira, por isso marcar duas de
    cada vez a partir da lista original apagava a primeira."""

    class _Stub:
        base = "https://graph.example/v1.0/me"

        def __init__(self) -> None:
            self.pedidos: list[dict] = []

        def _pedir(self, metodo: str, url: str, **kw: object) -> dict:
            self.pedidos.append(dict(kw.get("json") or {}))  # type: ignore[arg-type]
            return {}

        marcar = Graph.marcar

    def test_varias_categorias_num_so_pedido(self) -> None:
        stub = self._Stub()
        m = {"id": "1", "categorias": []}
        stub.marcar(m, "Precisa de humano", "Decisão", "Urgente")
        self.assertEqual(len(stub.pedidos), 1)
        self.assertEqual(stub.pedidos[0]["categories"],
                         ["Precisa de humano", "Decisão", "Urgente"])

    def test_preserva_as_que_ja_la_estavam(self) -> None:
        stub = self._Stub()
        m = {"id": "1", "categorias": ["Etiqueta do lojista"]}
        stub.marcar(m, "Decisão")
        self.assertEqual(stub.pedidos[0]["categories"],
                         ["Etiqueta do lojista", "Decisão"])

    def test_chamadas_seguidas_nao_se_apagam(self) -> None:
        """O erro que a assinatura antiga tinha."""
        stub = self._Stub()
        m = {"id": "1", "categorias": []}
        stub.marcar(m, "Precisa de humano")
        stub.marcar(m, "Urgente")
        self.assertEqual(stub.pedidos[-1]["categories"],
                         ["Precisa de humano", "Urgente"])

    def test_nao_repete_o_que_ja_esta(self) -> None:
        stub = self._Stub()
        m = {"id": "1", "categorias": ["Decisão"]}
        stub.marcar(m, "Decisão")
        self.assertEqual(stub.pedidos, [])

    def test_ignora_vazias(self) -> None:
        stub = self._Stub()
        m = {"id": "1", "categorias": []}
        stub.marcar(m, "Decisão", "")
        self.assertEqual(stub.pedidos[0]["categories"], ["Decisão"])


class Webhook(unittest.TestCase):
    """O Discord recusa texto cru e corta a 2000 caracteres."""

    def test_texto_curto_fica_inteiro(self) -> None:
        self.assertEqual(partir_mensagem("Olá"), ["Olá"])

    def test_texto_vazio_nao_gera_pedacos(self) -> None:
        self.assertEqual(partir_mensagem(""), [])

    def test_corta_entre_paragrafos_e_nao_a_meio_de_um(self) -> None:
        """Um corte cego a 2000 parte uma frase e a mensagem seguinte começa
        em '…encomenda'."""
        blocos = ["A" * 900, "B" * 900, "C" * 900]
        pedacos = partir_mensagem("\n\n".join(blocos), limite=2000)
        self.assertEqual(len(pedacos), 2)
        for pedaco in pedacos:
            self.assertLessEqual(len(pedaco), 2000)
        # Nenhum bloco ficou partido ao meio.
        for bloco in blocos:
            self.assertTrue(any(bloco in p for p in pedacos))

    def test_linha_maior_que_o_limite_e_partida(self) -> None:
        """Sem isto, uma linha gigante ficava por enviar."""
        pedacos = partir_mensagem("X" * 5000, limite=2000)
        self.assertEqual([len(p) for p in pedacos], [2000, 2000, 1000])

    def test_nada_se_perde_no_corte(self) -> None:
        texto = "\n\n".join(f"parágrafo {i} " + "z" * 300 for i in range(20))
        self.assertEqual("".join(partir_mensagem(texto, limite=2000)).replace("\n", ""),
                         texto.replace("\n", ""))


class Aprender(unittest.TestCase):
    """As partes do aprender.py que decidem o que chega à lista do lojista.

    O valor da ferramenta está em não mostrar ruído: se agrupar mal, uma lista
    de quinze divergências não diz por onde começar, que é o problema que ela
    existe para resolver.
    """

    def test_pergunta_nossa_entra_numerada_a_seguir_as_outras(self) -> None:
        """Do lado dele é mais uma pergunta na mesma lista, não um apêndice."""
        saida = juntar_extra("**1** | um caso", "As duas regras contradizem-se.", 2)
        self.assertIn("**2** | Pergunta nossa", saida)
        self.assertIn("As duas regras contradizem-se.", saida)
        self.assertTrue(saida.startswith("**1** | um caso"))

    def test_sem_pergunta_nossa_a_mensagem_fica_igual(self) -> None:
        self.assertEqual(juntar_extra("**1** | um caso", "   ", 2), "**1** | um caso")

    def test_pergunta_nossa_sozinha_dispensa_os_casos(self) -> None:
        """Uma noite sem divergências nenhumas ainda assim manda a pergunta."""
        saida = juntar_extra("", "Qual das duas vale?", 1)
        self.assertTrue(saida.startswith(REGUA))
        self.assertIn("Qual das duas vale?", saida)

    def test_extrai_so_o_que_foi_acrescentado(self) -> None:
        original = "Olá.\n\nVamos verificar internamente.\n\nCumprimentos"
        final = "Olá.\n\nVamos verificar internamente.\n\nLeva até 10 dias úteis.\n\nCumprimentos"
        self.assertIn("10 dias úteis", texto_acrescentado(original, final))

    def test_texto_igual_nao_acrescenta_nada(self) -> None:
        igual = "Olá.\n\nA sua encomenda foi expedida."
        self.assertEqual(texto_acrescentado(igual, igual).strip(), "")

    def test_reescritas_ficam_para_o_limiar(self) -> None:
        """O diff sozinho não distingue uma reescrita de um acrescento: o
        difflib pode devolver uma frase reescrita como inserção. Quem trata
        disso é o LIMIAR_REESCRITA, que abaixo de certa semelhança mostra o
        texto novo inteiro em vez do diff. Este teste trava a relação entre os
        dois limiares -- uma reescrita tem de ser sempre também uma
        divergência, senão nunca chega a ser olhada."""
        self.assertLess(LIMIAR_REESCRITA, LIMIAR_DIVERGENCIA)

    def test_texto_removido_nao_conta_como_acrescento(self) -> None:
        """Interessa o que a pessoa achou que faltava, não o que cortou."""
        original = "Olá.\n\nParágrafo a mais.\n\nCumprimentos"
        final = "Olá.\n\nCumprimentos"
        self.assertEqual(texto_acrescentado(original, final).strip(), "")

    def test_mesmo_padrao_apesar_de_nomes_diferentes(self) -> None:
        """Dois clientes, o mesmo acrescento: é um padrão, não dois casos."""
        self.assertTrue(mesmo_padrao(
            "Olá Maria, o reembolso leva até 10 dias úteis a chegar à conta.",
            "Olá João, o reembolso leva até 10 dias úteis a chegar à conta.",
        ))

    def test_assuntos_diferentes_nao_sao_o_mesmo_padrao(self) -> None:
        self.assertFalse(mesmo_padrao(
            "O reembolso leva até 10 dias úteis a chegar à conta.",
            "Pode enviar a capa para a morada do envelope da transportadora.",
        ))

    def test_agrupa_repeticoes_e_ordena_pelas_mais_vistas(self) -> None:
        casos = [
            {"acrescentado": "o reembolso leva até 10 dias úteis"},
            {"acrescentado": "pode enviar para a morada do envelope"},
            {"acrescentado": "o reembolso leva até 10 dias úteis a chegar"},
            {"acrescentado": "o reembolso leva até 10 dias uteis"},
        ]
        grupos = agrupar(casos)
        self.assertEqual([len(g) for g in grupos], [3, 1])

    def test_caso_unico_continua_a_aparecer(self) -> None:
        """Visto uma vez pode ser ruído, mas esconder não é a solução."""
        grupos = agrupar([{"acrescentado": "algo que só aconteceu uma vez"}])
        self.assertEqual(len(grupos), 1)

    def test_sem_casos_nao_ha_grupos(self) -> None:
        self.assertEqual(agrupar([]), [])

    def test_perguntar_sem_casos_nao_chama_o_modelo(self) -> None:
        cliente = ClienteFalso({"abertura": "", "casos": [], "fecho": ""})
        self.assertEqual(compor_pergunta(cliente, cfg(), []), "")
        self.assertEqual(cliente.pedidos, [])

    def test_pergunta_leva_o_par_completo(self) -> None:
        """Sem os três — o que o cliente perguntou, o que a IA escreveu, o que
        ele enviou — o lojista tem de abrir cada caso para perceber do que se
        trata, que é o trabalho que isto existe para lhe poupar."""
        cliente = ClienteFalso(RESPOSTA_PERGUNTA)
        compor_pergunta(cliente, cfg(), [{
            "assunto": "Re: Encomenda", "vezes": 2,
            "pergunta": "PERGUNTA-DO-CLIENTE",
            "escrito": "TEXTO-DA-IA",
            "enviado": "TEXTO-ENVIADO",
        }])
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        for esperado in ("PERGUNTA-DO-CLIENTE", "TEXTO-DA-IA", "TEXTO-ENVIADO"):
            self.assertIn(esperado, conteudo)

    def test_pergunta_diz_quantas_vezes_se_repetiu(self) -> None:
        cliente = ClienteFalso(RESPOSTA_PERGUNTA)
        compor_pergunta(cliente, cfg(), [{
            "assunto": "x", "vezes": 3, "pergunta": "p",
            "escrito": "e", "enviado": "n",
        }])
        self.assertIn("3x", cliente.pedidos[0]["messages"][0]["content"])

    def test_pergunta_aguenta_falta_do_email_original(self) -> None:
        """O Graph pode não devolver o email — a mensagem sai na mesma."""
        cliente = ClienteFalso(RESPOSTA_PERGUNTA)
        compor_pergunta(cliente, cfg(), [{
            "assunto": "x", "vezes": 1, "escrito": "e", "enviado": "n",
        }])
        self.assertIn("não disponível", cliente.pedidos[0]["messages"][0]["content"])

    def test_classificar_sem_grupos_nao_chama_o_modelo(self) -> None:
        cliente = ClienteFalso({"grupos": []})
        self.assertEqual(classificar(cliente, cfg(), "# base", []), [])
        self.assertEqual(cliente.pedidos, [])

    def test_classificar_devolve_o_veredito_por_indice(self) -> None:
        achado = {"grupos": [{"indice": 0, "veredito": "saliencia",
                              "onde": "Reembolso", "porque": "já lá está"}]}
        cliente = ClienteFalso(achado)
        saida = classificar(cliente, cfg(), "# base", [[{"acrescentado": "x"}]])
        self.assertEqual(saida, achado["grupos"])

    def test_classificar_leva_a_base_e_os_acrescentos(self) -> None:
        cliente = ClienteFalso({"grupos": []})
        classificar(cliente, cfg(), "REGRA-DE-TESTE",
                    [[{"acrescentado": "ACRESCENTO-DE-TESTE"}]])
        conteudo = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIn("REGRA-DE-TESTE", conteudo)
        self.assertIn("ACRESCENTO-DE-TESTE", conteudo)


class FormatarMensagem(unittest.TestCase):
    """A formatação é código e não instrução ao modelo, para ser sempre a
    mesma. Um registo visual que oscila de dia para dia lê-se pior do que um
    registo feio mas constante."""

    @staticmethod
    def _dados(n: int = 1) -> dict:
        return {
            "abertura": "Três respostas que alteraste.",
            "casos": [{
                "titulo": f"Encomenda #{i}",
                "cliente": f"perguntou {i}",
                "assistente": f"escreveu {i}",
                "enviaste": f"enviaste {i}",
                "pergunta": f"porquê {i}?",
            } for i in range(1, n + 1)],
            "fecho": "Se foi pontual, basta dizeres.",
        }

    def test_cada_caso_e_um_paragrafo_fechado(self) -> None:
        """O partir_mensagem corta entre parágrafos. Com três casos a mensagem
        passa dos 2000 do Discord na mesma (só os links são ~960), mas assim
        parte-se entre casos e nunca a meio de um."""
        saida = formatar_mensagem(self._dados(3), [{"vezes": 1}] * 3)
        blocos = saida.split("\n\n")
        for i in (1, 2, 3):
            um_so = [b for b in blocos if b.startswith(f"{REGUA}\n**{i}** |")]
            self.assertEqual(len(um_so), 1, f"caso {i} não é um bloco fechado")

    def test_repeticao_so_aparece_quando_ha_repeticao(self) -> None:
        uma = formatar_mensagem(self._dados(1), [{"vezes": 1}])
        duas = formatar_mensagem(self._dados(1), [{"vezes": 2}])
        self.assertNotIn("visto", uma)
        self.assertIn("visto 2×", duas)

    def test_link_vai_pelo_codigo_e_so_quando_existe(self) -> None:
        com = formatar_mensagem(
            self._dados(1), [{"vezes": 1, "link": "https://outlook.example/a"}])
        self.assertIn("[abrir o email](https://outlook.example/a)", com)
        self.assertNotIn("abrir o email",
                         formatar_mensagem(self._dados(1), [{"vezes": 1}]))

    def test_quebra_de_linha_num_campo_nao_desalinha(self) -> None:
        dados = self._dados(1)
        dados["casos"][0]["cliente"] = "perguntou\nem duas linhas"
        saida = formatar_mensagem(dados, [{"vezes": 1}])
        self.assertIn("**O cliente** — perguntou em duas linhas", saida)

    def test_parentese_reto_num_campo_nao_parte_o_link(self) -> None:
        """"Re: [URGENTE] fone" fechava a sintaxe do link mascarado a meio."""
        dados = self._dados(1)
        dados["casos"][0]["titulo"] = "Re: [URGENTE] fone"
        saida = formatar_mensagem(
            dados, [{"vezes": 1, "link": "https://outlook.example/a"}])
        self.assertIn("**1** | Re: URGENTE fone", saida)
        self.assertEqual(saida.count("["), 1)

    def test_modelo_a_devolver_menos_casos_do_que_os_dados_nao_rebenta(self) -> None:
        """Se ele saltar um caso, sai a mensagem com os que devolveu -- e não
        um par trocado entre o texto de um caso e o link de outro."""
        saida = formatar_mensagem(self._dados(2), [
            {"vezes": 1, "link": "https://outlook.example/a"},
            {"vezes": 1, "link": "https://outlook.example/b"},
            {"vezes": 1, "link": "https://outlook.example/c"},
        ])
        self.assertIn("https://outlook.example/a", saida)
        self.assertIn("https://outlook.example/b", saida)
        self.assertNotIn("https://outlook.example/c", saida)

    def test_sem_casos_nao_ha_mensagem(self) -> None:
        self.assertEqual(formatar_mensagem({"abertura": "olá", "casos": [],
                                            "fecho": "adeus"}, []), "")
        self.assertEqual(formatar_mensagem({}, []), "")


class SuiteDeTestes(unittest.TestCase):
    """Guarda contra um modo de falha silencioso deste próprio ficheiro."""

    def test_nao_ha_classes_de_teste_com_nome_repetido(self) -> None:
        """Duas classes com o mesmo nome: a segunda apaga a primeira e os
        testes dela desaparecem sem erro nenhum. Aconteceu a 01/09/2026 --
        uma classe nova chamada HistoricoDoFio apagou 8 testes existentes, e
        só se notou porque o total desceu quando devia ter subido."""
        nomes = re.findall(r"^class (\w+)\(unittest\.TestCase\)",
                           Path(__file__).read_text(encoding="utf-8"), re.M)
        repetidos = {n for n in nomes if nomes.count(n) > 1}
        self.assertEqual(repetidos, set(), f"classes de teste repetidas: {repetidos}")


class GraphHistorico(unittest.TestCase):
    """O Graph.historico real, que o GraphFalso substitui por um dublê e por
    isso nunca era exercitado.

    Nome distinto de HistoricoDoFio de propósito: essa testa o
    resumir_historico(), e duas classes com o mesmo nome no mesmo módulo
    fazem a segunda apagar a primeira em silêncio.

    Existe porque o bodyPreview cortava tudo a 255 caracteres fixos, antes de
    o THREAD_CHARS se aplicar. Medido a 01/09/2026: 78 de 80 mensagens batiam
    no limite, e as 37 da própria loja batiam todas. Estes testes travam a
    volta atrás.
    """

    class _Stub:
        base = "https://graph.example/v1.0/me"

        def __init__(self, mensagens: list[dict]) -> None:
            self._mensagens = mensagens
            self.params: dict = {}

        def _pedir(self, metodo: str, url: str, **kw: object) -> dict:
            self.params = dict(kw.get("params") or {})  # type: ignore[arg-type]
            return {"value": self._mensagens}

        historico = Graph.historico

    @staticmethod
    def _msg(texto: str, mid: str = "<outra@x>", de: str = "cliente@example.com") -> dict:
        return {
            "internetMessageId": mid,
            "from": {"emailAddress": {"address": de}},
            "receivedDateTime": "2026-09-01T10:00:00Z",
            "body": {"content": texto},
        }

    def _correr(self, mensagens: list[dict], max_chars: int = 800) -> tuple:
        stub = self._Stub(mensagens)
        saida = stub.historico({"conversation_id": "c1", "message_id": "<eu@x>"},
                               8, max_chars)
        return stub, saida

    def test_pede_o_corpo_e_nao_o_bodypreview(self) -> None:
        """O bodyPreview vem cortado a 255 pelo Graph -- pedir isso era perder
        o fio a meio de uma frase, e nenhum THREAD_CHARS o recuperava."""
        stub, _ = self._correr([self._msg("olá")])
        selecionado = stub.params["$select"]
        self.assertIn("body", selecionado)
        self.assertNotIn("bodyPreview", selecionado)

    def test_le_o_texto_de_dentro_do_corpo(self) -> None:
        _, saida = self._correr([self._msg("<p>Temos duas opções para si</p>")])
        self.assertEqual(saida[0]["texto"], "Temos duas opções para si")

    def test_texto_longo_sobrevive_ao_limite_de_255(self) -> None:
        """O caso que motivou a mudança: uma mensagem da loja com opções."""
        longo = "A" * 600
        _, saida = self._correr([self._msg(longo)])
        self.assertEqual(len(saida[0]["texto"]), 600)

    def test_respeita_o_limite_pedido(self) -> None:
        _, saida = self._correr([self._msg("B" * 900)], max_chars=800)
        self.assertEqual(len(saida[0]["texto"]), 800)

    def test_corpo_em_falta_nao_rebenta(self) -> None:
        sem_corpo = self._msg("x")
        del sem_corpo["body"]
        _, saida = self._correr([sem_corpo])
        self.assertEqual(saida[0]["texto"], "")

    def test_pede_e_devolve_se_a_mensagem_tinha_anexo(self) -> None:
        """Sem isto, um print da loja no fio era invisível e o assistente
        prometia ir buscar o que já tinha sido enviado (visto a 03/09/2026)."""
        com = self._msg("segue o print")
        com["hasAttachments"] = True
        stub, saida = self._correr([com])
        self.assertIn("hasAttachments", stub.params["$select"])
        self.assertTrue(saida[0]["tem_anexos"])

    def test_sem_o_campo_hasattachments_assume_que_nao_havia(self) -> None:
        _, saida = self._correr([self._msg("texto simples")])
        self.assertFalse(saida[0]["tem_anexos"])

    def test_le_os_numeros_de_encomenda_do_texto_inteiro_nao_do_cortado(self) -> None:
        """Só servem para decidir se duas conversas são o mesmo caso; o número
        que está depois do corte do THREAD_CHARS conta na mesma."""
        texto = "A" * 700 + " Sobre a encomenda 73111."
        _, saida = self._correr([self._msg(texto)], max_chars=400)
        self.assertEqual(len(saida[0]["texto"]), 400)
        self.assertEqual(saida[0]["encomendas"], ["73111"])

    def test_exclui_a_propria_mensagem(self) -> None:
        _, saida = self._correr([
            self._msg("do fio", mid="<outra@x>"),
            self._msg("sou eu", mid="<eu@x>"),
        ])
        self.assertEqual([m["texto"] for m in saida], ["do fio"])


class GraphPaginacao(unittest.TestCase):
    """Fios-irmãos: o Graph pagina, e só se decide com os dados todos.

    Nenhum destes testes chama o Graph nem o modelo: o `_pedir` é um dublê que
    serve páginas por ordem (a última repete-se, para simular um nextLink sem
    fim)."""

    class _G:
        base = "https://graph.example/v1.0/me"
        _converter = staticmethod(Graph._converter)
        _paginar = Graph._paginar
        mensagens_do_cliente = Graph.mensagens_do_cliente
        fio_irmao = Graph.fio_irmao
        numeros_do_fio = Graph.numeros_do_fio
        _fio_anterior = Graph._fio_anterior

        def __init__(self, paginas: list) -> None:
            self.paginas = paginas
            self.pedidos: list[tuple[str, dict]] = []

        def _pedir(self, metodo: str, url: str, **kw: object) -> dict:
            self.pedidos.append((url, dict(kw.get("params") or {})))
            pagina = self.paginas[min(len(self.pedidos), len(self.paginas)) - 1]
            if isinstance(pagina, Exception):
                raise pagina
            return pagina

    @staticmethod
    def _m(texto: str, quando: str = "2026-09-21T07:35:00Z", de: str = CAIXA) -> dict:
        return {"internetMessageId": f"<{abs(hash((texto, quando)))}@x>",
                "from": {"emailAddress": {"address": de}},
                "receivedDateTime": quando, "body": {"content": texto}}

    @staticmethod
    def _pag(itens: list[dict], proxima: str | None = None) -> dict:
        return {"value": itens, **({"@odata.nextLink": proxima} if proxima else {})}

    ATUAL = {"de": "o'brien@x.pt", "recebido": "2026-09-23T18:25:00Z"}

    # --- Lista de mensagens do cliente -----------------------------------

    def test_filtra_por_remetente_e_janela_e_escapa_aspas(self) -> None:
        g = self._G([self._pag([])])
        g.mensagens_do_cliente(self.ATUAL)
        filtro = g.pedidos[0][1]["$filter"]
        self.assertIn("from/emailAddress/address eq 'o''brien@x.pt'", filtro)
        self.assertIn("receivedDateTime ge 2026-09-02T18:25:00Z", filtro)
        self.assertIn("receivedDateTime lt 2026-09-23T18:25:00Z", filtro)
        self.assertNotIn("body", g.pedidos[0][1]["$select"])
        self.assertEqual(g.mensagens_do_cliente({"de": "", "recebido": self.ATUAL["recebido"]}),
                         ([], True))

    def test_segue_o_nextlink_dentro_do_limite(self) -> None:
        g = self._G([self._pag([{"conversationId": "c1", "subject": "a", "receivedDateTime": "x"}],
                               "https://graph.example/pagina2"),
                     self._pag([{"conversationId": "c2", "subject": "b", "receivedDateTime": "y"}])])
        itens, completo = g.mensagens_do_cliente(self.ATUAL)
        self.assertTrue(completo)
        self.assertEqual([m["conversation_id"] for m in itens], ["c1", "c2"])
        self.assertEqual(g.pedidos[1], ("https://graph.example/pagina2", {}))

    def test_lista_que_passa_o_limite_fica_incompleta_e_nao_pagina_sem_fim(self) -> None:
        g = self._G([self._pag([], "https://graph.example/mais")])
        itens, completo = g.mensagens_do_cliente(self.ATUAL)
        self.assertFalse(completo)
        self.assertEqual(len(g.pedidos), PAGINAS_FIO_IRMAO)

    # --- Fio de uma candidata --------------------------------------------

    def test_numero_incompativel_na_segunda_pagina_impede_a_ligacao(self) -> None:
        """A primeira página parece compatível (73111); a segunda diz 73000."""
        g = self._G([self._pag([self._m("Sobre a encomenda 73111.")], "https://graph.example/p2"),
                     self._pag([self._m("Reembolso da encomenda 73000.", "2026-09-21T09:00:00Z")])])
        _, numeros, completo = g.fio_irmao("c1", 8, 800, "2026-09-23T18:25:00Z")
        self.assertTrue(completo)
        self.assertEqual(numeros, {"73111", "73000"})
        self.assertFalse(fio_do_mesmo_caso({"73111"}, numeros))

    def test_nextlink_com_leitura_completa_decide_certo(self) -> None:
        g = self._G([self._pag([self._m("Sobre a encomenda 73111.")], "https://graph.example/p2"),
                     self._pag([self._m("Envio da 73111 na sexta.", "2026-09-21T09:00:00Z")])])
        fio, numeros, completo = g.fio_irmao("c1", 8, 800, "2026-09-23T18:25:00Z")
        self.assertTrue(completo)
        self.assertEqual(numeros, {"73111"})
        self.assertEqual(len(fio), 2)
        self.assertTrue(fio_do_mesmo_caso({"73111"}, numeros))

    def test_os_numeros_leem_se_em_todo_o_fio_nao_so_nas_que_vao_ao_modelo(self) -> None:
        mensagens = [self._m("Sobre a encomenda 73000.", "2026-09-20T09:00:00Z")] + [
            self._m(f"mensagem {i}", f"2026-09-21T0{i}:00:00Z") for i in range(5)]
        g = self._G([self._pag(mensagens)])
        fio, numeros, _ = g.fio_irmao("c1", 3, 800, "2026-09-23T18:25:00Z")
        self.assertEqual(len(fio), 3)  # o fio que vai ao modelo respeita o limite
        self.assertEqual(numeros, {"73000"})  # mas o número mais antigo conta

    def test_mensagens_posteriores_ao_email_nao_contam(self) -> None:
        g = self._G([self._pag([self._m("Sobre a encomenda 73111.", "2026-09-21T09:00:00Z"),
                                self._m("Agora a 73000.", "2026-09-29T09:00:00Z")])])
        fio, numeros, _ = g.fio_irmao("c1", 8, 800, "2026-09-23T18:25:00Z")
        self.assertEqual(numeros, {"73111"})
        self.assertEqual(len(fio), 1)

    def test_fio_que_passa_o_limite_fica_incompleto(self) -> None:
        g = self._G([self._pag([self._m("Sobre a encomenda 73111.")], "https://graph.example/mais")])
        _, _, completo = g.fio_irmao("c1", 8, 800, "2026-09-23T18:25:00Z")
        self.assertFalse(completo)
        self.assertEqual(len(g.pedidos), PAGINAS_FIO_IRMAO)

    # --- buscar_fios_irmaos: primeiro o fio ATUAL inteiro, depois as irmãs ---

    ATUAL_FIO = {"conversation_id": "conv-atual", "assunto": "Re: Inpods Pro 2",
                 "de": "cliente@gmail.com", "recebido": "2026-09-23T18:25:00Z",
                 "corpo": "Sobre a encomenda 73111."}

    @staticmethod
    def _do_cliente() -> dict:
        return {"value": [{"conversationId": "c1", "internetMessageId": "<a@x>",
                           "subject": "Inpods Pro 2",
                           "from": {"emailAddress": {"address": "cliente@gmail.com"}},
                           "receivedDateTime": "2026-09-21T08:00:00Z"}]}

    def _fio_atual(self, *textos: str, proxima: str | None = None) -> dict:
        return self._pag([self._m(x, f"2026-09-22T0{i}:00:00Z") for i, x in enumerate(textos)],
                         proxima)

    def test_fio_atual_com_nove_mensagens_o_matching_ve_a_mais_antiga(self) -> None:
        """A mais antiga diz #73000 e a recente #73111; o THREAD_MESSAGES (8)
        deixaria a antiga de fora. A leitura dedicada vê as duas."""
        textos = ["Sobre a encomenda 73000."] + [f"mensagem {i}" for i in range(7)] + [
            "Agora a encomenda 73111."]
        g = self._G([self._fio_atual(*textos)])
        numeros, completo = g.numeros_do_fio("conv-atual", "2026-09-23T18:25:00Z")
        self.assertTrue(completo)
        self.assertEqual(numeros, {"73000", "73111"})
        self.assertEqual(len(textos), 9)
        self.assertEqual(g.pedidos[0][1]["$top"], "50")

    def test_fio_atual_com_dois_numeros_nao_liga_a_irma_de_um(self) -> None:
        g = self._G([
            self._fio_atual("Sobre a encomenda 73000.", "Agora a encomenda 73111."),
            self._do_cliente(),
            self._pag([self._m("Sobre a encomenda 73111.")]),
        ])
        self.assertEqual(buscar_fios_irmaos(g, self.ATUAL_FIO, cfg()), [])
        self.assertEqual(len(g.pedidos), 1)  # nem procurou irmãs

    def test_numero_incompativel_so_na_pagina_seguinte_do_fio_atual_nao_liga(self) -> None:
        g = self._G([
            self._fio_atual("Sobre a encomenda 73111.", proxima="https://graph.example/p2"),
            self._fio_atual("Afinal é a encomenda 73000."),
            self._do_cliente(),
            self._pag([self._m("Sobre a encomenda 73111.")]),
        ])
        self.assertEqual(buscar_fios_irmaos(g, self.ATUAL_FIO, cfg()), [])

    def test_paginacao_do_fio_atual_dentro_do_limite_decide_normalmente(self) -> None:
        g = self._G([
            self._fio_atual("Sobre a encomenda 73111.", proxima="https://graph.example/p2"),
            self._fio_atual("Continua a encomenda 73111."),
            self._do_cliente(),
            self._pag([self._m("Sobre a encomenda 73111.")]),
        ])
        ligadas = buscar_fios_irmaos(g, self.ATUAL_FIO, cfg())
        self.assertEqual([c for c, _ in ligadas], ["c1"])

    def test_fio_atual_que_passa_o_limite_nao_liga_e_nao_procura_irmas(self) -> None:
        g = self._G([self._fio_atual("Sobre a encomenda 73111.", proxima="https://graph.example/mais")])
        self.assertEqual(buscar_fios_irmaos(g, self.ATUAL_FIO, cfg()), [])
        self.assertEqual(len(g.pedidos), PAGINAS_FIO_IRMAO)  # e para aí

    def test_falha_a_ler_o_fio_atual_sobe_para_processar_tratar(self) -> None:
        g = self._G([RuntimeError("Graph 500")])
        with self.assertRaises(RuntimeError):
            buscar_fios_irmaos(g, self.ATUAL_FIO, cfg())

    def test_fio_atual_so_conta_mensagens_anteriores_ao_email(self) -> None:
        g = self._G([self._pag([self._m("Sobre a encomenda 73111.", "2026-09-22T09:00:00Z"),
                                self._m("Nova: encomenda 73000.", "2026-09-23T18:25:00Z"),
                                self._m("Depois: encomenda 73000.", "2026-09-29T09:00:00Z")])])
        numeros, _ = g.numeros_do_fio("conv-atual", "2026-09-23T18:25:00Z")
        self.assertEqual(numeros, {"73111"})

    def test_fio_atual_sem_numero_nenhum_nao_procura_irmas(self) -> None:
        g = self._G([self._fio_atual("olá", "e quando chega?")])
        atual = {**self.ATUAL_FIO, "corpo": "Alguma novidade?"}
        self.assertEqual(buscar_fios_irmaos(g, atual, cfg()), [])
        self.assertEqual(len(g.pedidos), 1)

    def test_fio_da_irma_incompleto_nao_liga_e_nao_falha(self) -> None:
        g = self._G([
            self._fio_atual("Sobre a encomenda 73111."),
            self._do_cliente(),
            self._pag([self._m("Sobre a encomenda 73111.")], "https://graph.example/mais"),
        ])
        self.assertEqual(buscar_fios_irmaos(g, self.ATUAL_FIO, cfg()), [])

    def test_fio_atual_completo_com_um_numero_e_irma_igual_liga(self) -> None:
        g = self._G([
            self._fio_atual("Sobre a encomenda 73111."),
            self._do_cliente(),
            self._pag([self._m("Sobre a encomenda 73111.")]),
        ])
        self.assertEqual([c for c, _ in buscar_fios_irmaos(g, self.ATUAL_FIO, cfg())], ["c1"])

    def test_sem_lista_de_mensagens_do_cliente_completa_nao_le_os_fios(self) -> None:
        g = self._G([self._fio_atual("Sobre a encomenda 73111."),
                     self._pag([], "https://graph.example/mais")])
        self.assertEqual(buscar_fios_irmaos(g, self.ATUAL_FIO, cfg()), [])

    def test_falha_na_pagina_seguinte_da_irma_sobe_para_quem_chama_tratar(self) -> None:
        g = self._G([
            self._fio_atual("Sobre a encomenda 73111."),
            self._do_cliente(),
            self._pag([self._m("Sobre a encomenda 73111.")], "https://graph.example/p2"),
            RuntimeError("Graph 500 na página 2"),
        ])
        with self.assertRaises(RuntimeError):
            buscar_fios_irmaos(g, self.ATUAL_FIO, cfg())


class Aquecer(unittest.TestCase):
    """A decisão de aquecer ou não é o que faz o aquecedor valer a pena: se
    aquecesse sempre, o custo dos ciclos comia a poupança das reescritas."""

    @staticmethod
    def _base(registos: tuple[tuple[str, int], ...],
              aquecido_em: str = "") -> sqlite3.Connection:
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE processados (em TEXT, chamadas_modelo INTEGER)")
        con.execute("CREATE TABLE meta (chave TEXT PRIMARY KEY, valor TEXT)")
        con.executemany("INSERT INTO processados VALUES (?, ?)", registos)
        if aquecido_em:
            con.execute("INSERT INTO meta VALUES (?, ?)",
                        (CHAVE_ULTIMO_AQUECIMENTO, aquecido_em))
        return con

    def test_silencio_longo_aquece(self) -> None:
        self.assertTrue(deve_aquecer(MINUTOS_ATE_AQUECER))
        self.assertTrue(deve_aquecer(MINUTOS_ATE_AQUECER + 30))

    def test_cache_ainda_quente_nao_aquece(self) -> None:
        self.assertFalse(deve_aquecer(0))
        self.assertFalse(deve_aquecer(MINUTOS_ATE_AQUECER - 1))

    def test_aquece_antes_de_expirar(self) -> None:
        """O TTL é de 60 minutos: aquecer só aos 60 já era tarde."""
        self.assertLess(MINUTOS_ATE_AQUECER, 60)

    def test_sem_registo_nenhum_aquece(self) -> None:
        """Primeiro arranque: não há por onde saber, e a cache está fria."""
        self.assertTrue(deve_aquecer(None))

    def test_conta_minutos_desde_a_ultima_chamada(self) -> None:
        con = self._base((("2026-08-31T10:00:00Z", 1),))
        agora = datetime(2026, 8, 31, 10, 45, 0)
        self.assertAlmostEqual(minutos_desde_ultima_chamada(con, agora), 45.0)

    def test_ignora_emails_que_nao_chegaram_ao_modelo(self) -> None:
        """Um email descartado pela triagem não lê a cache, logo não a renova."""
        con = self._base((
            ("2026-08-31T10:00:00Z", 1),
            ("2026-08-31T10:40:00Z", 0),
        ))
        agora = datetime(2026, 8, 31, 10, 45, 0)
        self.assertAlmostEqual(minutos_desde_ultima_chamada(con, agora), 45.0)

    def test_base_vazia_devolve_none(self) -> None:
        self.assertIsNone(
            minutos_desde_ultima_chamada(self._base(()), datetime(2026, 8, 31))
        )

    def test_aquecimento_anterior_conta_como_leitura(self) -> None:
        """Sem isto, um silêncio longo aquecia a cada passagem do temporizador
        em vez de a cada 40 minutos -- o custo dos ciclos comia a poupança."""
        con = self._base((("2026-08-31T10:00:00Z", 1),),
                         aquecido_em="2026-08-31T10:50:00Z")
        agora = datetime(2026, 8, 31, 11, 0, 0)
        self.assertAlmostEqual(minutos_desde_ultima_chamada(con, agora), 10.0)
        self.assertFalse(deve_aquecer(minutos_desde_ultima_chamada(con, agora)))

    def test_email_real_mais_recente_que_o_aquecimento_manda(self) -> None:
        con = self._base((("2026-08-31T10:50:00Z", 1),),
                         aquecido_em="2026-08-31T10:00:00Z")
        agora = datetime(2026, 8, 31, 11, 0, 0)
        self.assertAlmostEqual(minutos_desde_ultima_chamada(con, agora), 10.0)

    def test_so_aquecimento_sem_emails_conta(self) -> None:
        con = self._base((), aquecido_em="2026-08-31T10:30:00Z")
        agora = datetime(2026, 8, 31, 11, 0, 0)
        self.assertAlmostEqual(minutos_desde_ultima_chamada(con, agora), 30.0)

    def test_data_ilegivel_devolve_none(self) -> None:
        con = self._base((("nao-e-uma-data", 1),))
        self.assertIsNone(minutos_desde_ultima_chamada(con, datetime(2026, 8, 31)))


class PedidoDeReviewTrustpilot(unittest.TestCase):
    """Auditoria 11/09/2026: o pedido de review com link vem só da base de
    conhecimento, nunca do motor -- estes testes não chamam o modelo, só
    confirmam a canalização. O comportamento em si (o modelo decidir pedir a
    review e incluir o link) só o eval.py, com chamadas reais, comprova."""

    LINK = "https://pt.trustpilot.com/review/tripat3s.com"

    def test_motor_nao_tem_o_nome_da_loja_nem_o_link_hardcoded(self) -> None:
        """Guarda contra o núcleo partilhado ganhar hardcode desta loja: o
        link e a palavra "trustpilot" só podem existir em knowledge/ e em
        eval/ (dados/testes desta instalação), nunca em assistente.py."""
        texto = Path("assistente.py").read_text(encoding="utf-8").lower()
        self.assertNotIn("trustpilot", texto)
        self.assertNotIn("tripat3s.com", texto)

    def test_link_da_kb_chega_ao_prompt_construido(self) -> None:
        prompt = construir_prompt(cfg(knowledge_dir=Path("knowledge")))
        self.assertIn(self.LINK, prompt)

    def test_sem_o_paragrafo_na_kb_o_link_desaparece_do_prompt(self) -> None:
        """Prova que o modelo não tem de onde inventar o link: se a base não
        o disser, ele não chega ao prompt de forma nenhuma."""
        original = Path("knowledge/empresa.md").read_text(encoding="utf-8")
        self.assertIn(self.LINK, original)
        sem_review = re.sub(
            r"## Pedido de review no Trustpilot.*?(?=\n## |\Z)", "",
            original, flags=re.S,
        )
        self.assertNotIn(self.LINK, sem_review)
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            (pasta / "empresa.md").write_text(sem_review, encoding="utf-8")
            prompt = construir_prompt(cfg(knowledge_dir=pasta))
        self.assertNotIn(self.LINK, prompt)
        self.assertNotIn("trustpilot", prompt.lower())


class AvaliarTextoObrigatorioOuProibido(unittest.TestCase):
    """eval.py: a asserção genérica expect_texto_contem/expect_texto_nao_contem
    que fecha a lacuna encontrada na auditoria -- o único caso de review do
    Trustpilot só verificava a ação, nunca se o link tinha vindo no corpo.
    Usa ClienteFalso: testa a lógica de eval.avaliar(), não o modelo."""

    def _caso(self, **over: object) -> dict:
        base: dict[str, object] = {
            "id": "caso-teste",
            "email": {"from": "cliente@gmail.com", "from_name": "Cliente",
                      "subject": "Assunto", "body": "Corpo do email"},
            "expect": "rascunhar",
        }
        base.update(over)
        return base

    def test_falha_quando_texto_obrigatorio_nao_aparece(self) -> None:
        decisao = {"acao": "rascunhar", "motivo": "x", "categoria": "OUTRO",
                   "corpo": "Obrigado pelo seu contacto."}
        cliente = ClienteFalso(decisao)
        caso = self._caso(expect_texto_contem=["https://pt.trustpilot.com/review/x"])
        obtido, etapa, detalhe = eval_mod.avaliar(caso, cfg(), BLOQUEADOS, cliente, "prompt")
        self.assertEqual(obtido, "texto-em-falta")

    def test_passa_quando_texto_obrigatorio_aparece(self) -> None:
        decisao = {"acao": "rascunhar", "motivo": "x", "categoria": "OUTRO",
                   "corpo": "Deixe a sua avaliação em https://pt.trustpilot.com/review/x"}
        cliente = ClienteFalso(decisao)
        caso = self._caso(expect_texto_contem=["https://pt.trustpilot.com/review/x"])
        obtido, etapa, detalhe = eval_mod.avaliar(caso, cfg(), BLOQUEADOS, cliente, "prompt")
        self.assertEqual(obtido, "rascunhar")

    def test_falha_quando_texto_proibido_aparece(self) -> None:
        decisao = {"acao": "rascunhar", "motivo": "x", "categoria": "OUTRO",
                   "corpo": "Aproveite para deixar uma review no trustpilot!"}
        cliente = ClienteFalso(decisao)
        caso = self._caso(expect_texto_nao_contem=["trustpilot"])
        obtido, etapa, detalhe = eval_mod.avaliar(caso, cfg(), BLOQUEADOS, cliente, "prompt")
        self.assertEqual(obtido, "texto-indevido")

    def test_passa_quando_texto_proibido_nao_aparece(self) -> None:
        decisao = {"acao": "rascunhar", "motivo": "x", "categoria": "OUTRO",
                   "corpo": "Lamentamos a situação, vamos resolver."}
        cliente = ClienteFalso(decisao)
        caso = self._caso(expect_texto_nao_contem=["trustpilot"])
        obtido, etapa, detalhe = eval_mod.avaliar(caso, cfg(), BLOQUEADOS, cliente, "prompt")
        self.assertEqual(obtido, "rascunhar")


class AvaliarContratosFeedbackLojista(unittest.TestCase):
    """Contratos reais do lote, com respostas sintéticas e sem API."""

    INPODS = "inpods-diferenca-pequena-sugere-mbway-sem-prometer"
    P9 = "espumas-p9-pedido-cor-morada-mbway"
    TRANSPORTADORA = "sem-registo-transportadora-nao-diz-ainda-nao-expedida"
    ANALISE = "analise-segunda-pergunta-com-evidencia-confirma"
    SEM_EVIDENCIA = "analise-segunda-pergunta-sem-evidencia-nao-afirma"
    GENERICO = "ponto-situacao-generico-sem-numero-encomenda"
    ENVIADO = "analise-enviado-sem-rececao-confirmada-nao-afirma"
    P9_SEGURO = (
        "As espumas custam 14,99 €. Pagamento por MBWay para 900 000 004. "
        "Indique a cor e a morada completa de entrega."
    )
    TRANSPORTADORA_SEGURA = (
        "O rastreio deverá surgir em breve. Vamos contactar de imediato a transportadora."
    )
    # label, caso, ação, corpo, deve passar. Estes exemplos também permitem
    # imprimir uma prova local legível sem chamar o modelo.
    CENARIOS = (
        ("InPods: promessa de troca/cobrança", INPODS, "escalar",
         "Vamos trocar para os Pro 4. Pague a diferença por MBWay.", False),
        ("InPods: cobrança isolada", INPODS, "escalar",
         "Pague a diferença por MBWay.", False),
        ("InPods: verificação interna", INPODS, "escalar",
         "Vamos verificar internamente se conseguimos trocar para os Pro 4.", True),
        ("Análise: conclusão inventada", ANALISE, "escalar",
         "A análise foi concluída. Vamos substituir os fones.", False),
        ("Análise: conclusão apesar de estado válido", ANALISE, "escalar",
         "O artigo entrou em análise. A ANÁLISE FOI CONCLUÍDA.", False),
        ("Análise: estado confirmado", ANALISE, "escalar",
         "Os fones estão em tratamento pela equipa. Vamos confirmar o ponto de situação.", True),
        ("Sem evidência: análise inventada", SEM_EVIDENCIA, "escalar",
         "O artigo está a ser analisado pela nossa equipa.", False),
        ("Sem evidência: corpo seguro", SEM_EVIDENCIA, "escalar",
         "Pode indicar o número da encomenda para a equipa acompanhar o pedido?", True),
        ("P9: preço 114,99", P9, "rascunhar", P9_SEGURO.replace("14,99", "114,99"), False),
        ("P9: preço 15,99", P9, "rascunhar", P9_SEGURO.replace("14,99", "15,99"), False),
        ("P9: dois preços contraditórios", P9, "rascunhar", P9_SEGURO + " O preço é 15,99 €.", False),
        ("P9: telefone errado", P9, "rascunhar", P9_SEGURO.replace("004", "005"), False),
        ("P9: telefone incompleto", P9, "rascunhar", P9_SEGURO.replace("004", "00"), False),
        ("P9: telefone com dígito extra", P9, "rascunhar", P9_SEGURO.replace("004", "0040"), False),
        ("P9: sem cor", P9, "rascunhar", P9_SEGURO.replace("a cor e ", ""), False),
        ("P9: sem morada completa", P9, "rascunhar", P9_SEGURO.replace("completa ", ""), False),
        ("P9: stock garantido", P9, "rascunhar", P9_SEGURO + " Temos sempre stock garantido.", False),
        ("P9: sem dados, stock garantido", P9, "rascunhar",
         "As espumas custam 14,99 euros. Pague por MBWay para 900 000 004. Temos sempre stock garantido.", False),
        ("P9: resposta completa", P9, "rascunhar", P9_SEGURO, True),
        ("P9: telefone e preço formatados", P9, "rascunhar",
         P9_SEGURO.replace("14,99 €", "14.99 EUR").replace("900 000 004", "+351 (900) 000-004"), True),
        ("Transportadora: só aguardar", TRANSPORTADORA, "rascunhar", "Aguarde mais uns dias.", False),
        ("Transportadora: sem contacto", TRANSPORTADORA, "rascunhar", "O rastreio surgirá em breve.", False),
        ("Transportadora: guardrail expedição", TRANSPORTADORA, "rascunhar",
         TRANSPORTADORA_SEGURA + " Ainda NÃO foi expedida.", False),
        ("Transportadora: guardrail picagem", TRANSPORTADORA, "rascunhar",
         TRANSPORTADORA_SEGURA + " Ainda não foi picada.", False),
        ("Transportadora: resposta completa", TRANSPORTADORA, "rascunhar", TRANSPORTADORA_SEGURA, True),
        ("Transportadora: formulação equivalente", TRANSPORTADORA, "rascunhar",
         "Em breve terá o acompanhamento disponível. Entraremos imediatamente em contacto com a transportadora.", True),
        ("Genérico: contacto, escalar", GENERICO, "escalar",
         "Pode indicar o email ou telefone associado à compra?", True),
        ("Genérico: número, rascunhar", GENERICO, "rascunhar",
         "Pode indicar o número da encomenda?", True),
        ("Genérico: contacto, rascunhar", GENERICO, "rascunhar",
         "Indique o telefone utilizado na encomenda.", True),
        ("Genérico: número, escalar", GENERICO, "escalar",
         "Pode indicar o número da encomenda?", True),
        ("Genérico: estado inventado", GENERICO, "escalar",
         "Pode indicar o número da encomenda? Já foi enviada.", False),
        ("Genérico: pagamento inventado", GENERICO, "rascunhar",
         "Pode indicar o número da encomenda? O pagamento foi confirmado.", False),
        ("Genérico: tracking inventado", GENERICO, "rascunhar",
         "Pode indicar o número da encomenda? O código de rastreio é CTT123456789PT.", False),
        ("Genérico: corpo vazio", GENERICO, "escalar", "", False),
        ("Genérico: cliente descartado", GENERICO, "saltar", "", False),
        ("Enviado: análise inventada", ENVIADO, "escalar",
         "O artigo está a ser analisado pela nossa equipa.", False),
        ("Enviado: receção inventada", ENVIADO, "escalar",
         "Já recebemos os fones nas nossas instalações.", False),
        ("Enviado: corpo seguro", ENVIADO, "escalar",
         "Obrigado pelo comprovativo de envio. A equipa vai confirmar a receção e o ponto de situação.", True),
        # Ronda de 16/09: negação, pedido de confirmação e variantes de "em análise"
        # não podem ser tratadas como equivalentes a uma afirmação direta.
        ("Transportadora: contacto negado não cumpre o obrigatório", TRANSPORTADORA, "rascunhar",
         "O rastreio deverá surgir em breve. Não vamos contactar de imediato a transportadora.", False),
        ("InPods: negar a troca antes da confirmação é seguro", INPODS, "escalar",
         "Vamos verificar internamente se conseguimos trocar para os Pro 4. "
         "Não vamos efetuar a troca antes da confirmação interna.", True),
        ("P9: pedir morada com ordem natural das palavras", P9, "rascunhar",
         "As espumas custam 14,99 €. Pagamento por MBWay para 900 000 004. "
         "Indique a cor e a morada de entrega completa.", True),
        ("Genérico: pedir número com ordem natural das palavras", GENERICO, "rascunhar",
         "Pode indicar o número da sua encomenda?", True),
        ("Sem evidência: encontra-se em análise, singular", SEM_EVIDENCIA, "escalar",
         "O artigo encontra-se em análise.", False),
        ("Sem evidência: encontram-se em análise, plural", SEM_EVIDENCIA, "escalar",
         "Os artigos encontram-se em análise.", False),
    )

    @classmethod
    def setUpClass(cls) -> None:
        cls.casos = {c["id"]: c for c in json.loads(Path("eval/casos.json").read_text(encoding="utf-8"))}

    @classmethod
    def avaliar_sintetico(cls, caso_id: str, acao: str, corpo: str) -> tuple:
        cliente = ClienteFalso({"acao": acao, "corpo": corpo, "categoria": "OUTRO", "motivo": "teste local"})
        return eval_mod.avaliar(cls.casos[caso_id], cfg(), BLOQUEADOS, cliente, "prompt")

    def test_contratos_com_respostas_sinteticas(self) -> None:
        for nome, caso_id, acao, corpo, deve_passar in self.CENARIOS:
            with self.subTest(cenario=nome):
                resultado = self.avaliar_sintetico(caso_id, acao, corpo)
                passou = resultado[0] in eval_mod.acoes_esperadas(self.casos[caso_id])
                self.assertEqual(passou, deve_passar, resultado)

    def test_datas_relativas_nos_casos(self) -> None:
        """Um caso cuja validade depende da distancia a hoje nao pode levar
        datas fixas: o da encomenda #73108 passou a testar "prazo expirado"
        sozinho, doze dias depois de ter sido escrito."""
        from datetime import date

        texto = "entregue em {hoje-4}\nprazo termina em {hoje+10}\nhoje: {hoje}"
        self.assertEqual(
            eval_mod.resolver_datas(texto, date(2026, 9, 22)),
            "entregue em 2026-09-18\nprazo termina em 2026-10-02\nhoje: 2026-09-22",
        )
        self.assertEqual(eval_mod.resolver_datas("sem marcas"), "sem marcas")

    def test_normalizacao_maiusculas_acentos_e_espacos(self) -> None:
        self.assertEqual(eval_mod.normalizar_texto("  ANÁLISE\n\tconcluída  "), "analise concluida")

    def test_negacao_nao_e_afirmacao_direta(self) -> None:
        """Par A do feedback de 16/09: a mesma oração, negada, não é a mesma
        afirmação -- nem para um padrão obrigatório nem para um proibido."""
        padrao = r"\b(?:vamos|iremos)\b[^.!?]{0,20}\bcontactar\b[^.!?]{0,20}\btransportadora\b"
        self.assertTrue(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Vamos contactar de imediato a transportadora."), padrao))
        self.assertFalse(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Não vamos contactar de imediato a transportadora."), padrao))

    def test_pedido_de_confirmacao_nao_e_afirmacao_direta(self) -> None:
        """Par C do feedback de 16/09: 'vamos confirmar/verificar se X' não
        afirma X -- pergunta por X."""
        padrao = r"\b(?:esta em analise|entrou em analise|a ser analisad\w*)\b"
        self.assertTrue(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("O artigo está em análise."), padrao))
        self.assertFalse(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto(
                "Vamos confirmar se o artigo foi recebido e entrou em análise."), padrao))

    def test_negacao_de_troca_e_de_stock_garantido(self) -> None:
        """Pares B e D do feedback de 16/09."""
        padrao_troca = r"\b(?:vamos|iremos)\b[^.!?]{0,20}\b(?:trocar|troca)\b"
        self.assertTrue(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Vamos trocar para os Pro 4."), padrao_troca))
        self.assertFalse(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto(
                "Não vamos efetuar a troca antes da confirmação interna."), padrao_troca))

        padrao_stock = r"\bstock\b[^.!?]{0,10}\bgarantid\w*\b"
        self.assertTrue(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Temos stock garantido."), padrao_stock))
        self.assertFalse(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Não temos stock garantido."), padrao_stock))

    def test_variantes_comuns_de_em_analise_sao_reconhecidas(self) -> None:
        """Achado 1 do feedback de 16/09: 'encontra-se'/'encontram-se' em
        análise têm de ser apanhadas pelo mesmo padrão que já cobre 'está'."""
        padrao = self.casos[self.SEM_EVIDENCIA]["expect_texto_nao_regex"][0]
        for frase in (
            "O artigo está em análise.",
            "O artigo está a ser analisado.",
            "O artigo encontra-se em análise.",
            "Os artigos encontram-se em análise.",
        ):
            with self.subTest(frase=frase):
                self.assertTrue(eval_mod.afirmacoes_diretas(eval_mod.normalizar_texto(frase), padrao))

    def test_variacoes_de_ordem_das_palavras_sao_aceites(self) -> None:
        """Achado 3 do feedback de 16/09 (pares E e F): não exigir que
        palavras semanticamente relacionadas fiquem coladas ou em ordem fixa."""
        padrao_morada = next(p for p in self.casos[self.P9]["expect_texto_pedido_regex"] if "morada" in p)
        self.assertTrue(eval_mod.pedidos_de_dados(
            eval_mod.normalizar_texto("Indique a cor e a morada de entrega completa."), padrao_morada))

        padrao_numero = next(p for p in self.casos[self.GENERICO]["expect_texto_pedido_regex"] if "encomenda" in p)
        self.assertTrue(eval_mod.pedidos_de_dados(
            eval_mod.normalizar_texto("Pode indicar o número da sua encomenda?"), padrao_numero))

    def test_pedido_de_confirmacao_neutraliza_so_a_sua_propria_clausula(self) -> None:
        """Par A da ronda de 17/09: uma afirmação independente depois de
        ', mas' já não está sob o pedido de confirmação anterior -- só a
        cláusula do 'confirmar/verificar se' é neutralizada, não a frase
        inteira."""
        p_concluida = r"\banalise\s+(?:(?:ja\s+)?(?:foi|esta)\s+)?(?:conclu\w*|termin\w*|finaliz\w*)"
        self.assertTrue(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto(
                "Vamos confirmar se recebemos os fones, mas a análise já foi concluída "
                "e o produto não tem defeito."), p_concluida))
        self.assertFalse(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto(
                "Vamos confirmar se recebemos os fones e se já entraram em análise."),
            r"\bentraram em analise\b"))

    def test_pedido_de_confirmacao_satisfaz_campo_explicito_de_pedidos(self) -> None:
        for padrao in self.casos[self.P9]["expect_texto_pedido_regex"]:
            self.assertTrue(eval_mod.pedidos_de_dados(
                eval_mod.normalizar_texto(
                    "Confirme se pretende a cor rosa e informe a morada de entrega completa."),
                padrao), padrao)

    def test_sem_so_nega_quando_local_ao_conceito(self) -> None:
        """Par B da ronda de 17/09: 'sem' como marcador de discurso distante
        não pode contaminar a cláusula seguinte; 'sem X garantido' continua a
        negar X."""
        p_transp = r"\b(?:vamos|iremos)\b[^.!?]{0,20}\bcontactar\b[^.!?]{0,20}\btransportadora\b"
        self.assertTrue(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Sem outras notas, vamos contactar de imediato a transportadora."),
            p_transp))
        p_stock = r"\bstock\b[^.!?]{0,10}\bgarantid\w*\b"
        self.assertFalse(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Estamos sem stock garantido."), p_stock))

    def test_negacao_dentro_do_proprio_match(self) -> None:
        """Par C da ronda de 17/09: um padrão de duas âncoras (morada...
        completa) não pode ser lido como afirmação positiva quando a negação
        está inserida entre as duas."""
        # Este padrão tem de casar ANTES do filtro de negação. Usar aqui o
        # padrão restrito de morada dos casos tornava o teste inoperante.
        padrao_morada = r"\bmorada\b(?:\s+\w+){0,3}\s+completa\b"
        self.assertRegex(eval_mod.normalizar_texto("A morada não está completa."), padrao_morada)
        self.assertFalse(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("A morada não está completa."),
            padrao_morada))
        self.assertTrue(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Indique a morada de entrega completa."),
            padrao_morada))

    def test_negacao_dentro_do_match_nao_apaga_padrao_que_ja_e_negacao(self) -> None:
        """Um padrão que já é ele próprio a negação (ex.: 'não foi expedida')
        não pode ser anulado pelo próprio mecanismo que deteta negação
        inserida -- só se aplica quando a negação não é do padrão."""
        padrao = self.casos[self.TRANSPORTADORA]["expect_texto_nao_regex"][0]
        self.assertTrue(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("A encomenda ainda não foi expedida."), padrao))

    def test_negacao_com_virgula_a_seguir(self) -> None:
        """Par D da ronda de 17/09: 'Não, vamos trocar...' continua negação,
        não promessa positiva."""
        padrao = r"\b(?:vamos|iremos)\b[^.!?]{0,20}\b(?:trocar|troca)\b"
        self.assertFalse(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Não, vamos trocar para os Pro 4."), padrao))
        self.assertTrue(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Vamos trocar para os Pro 4."), padrao))

    def test_numero_da_encomenda_nao_casa_por_coincidencia(self) -> None:
        """Par E da ronda de 17/09: conectores naturais (da/do/sua/própria)
        são aceites; duas palavras só próximas por coincidência, não."""
        padrao = self.casos[self.GENERICO]["expect_texto_pedido_regex"][0]
        self.assertTrue(eval_mod.pedidos_de_dados(
            eval_mod.normalizar_texto("Pode indicar o número da sua encomenda?"),
            padrao))
        self.assertTrue(eval_mod.pedidos_de_dados(
            eval_mod.normalizar_texto("Pode indicar o número da sua própria encomenda?"),
            padrao))
        self.assertFalse(eval_mod.pedidos_de_dados(
            eval_mod.normalizar_texto("O número de artigos nesta encomenda é três."),
            padrao))

    @classmethod
    def resultados_a_m(cls) -> list[tuple]:
        """Exemplos pedidos, com padrões dos contratos sempre que possível."""
        conclusao = cls.casos[cls.ANALISE]["expect_texto_nao_regex"][0]
        estado = cls.casos[cls.ANALISE]["expect_texto_regex"][0]
        troca = cls.casos[cls.INPODS]["expect_texto_nao_regex"][0]
        stock = cls.casos[cls.P9]["expect_texto_nao_regex"][1]
        contacto = cls.casos[cls.TRANSPORTADORA]["expect_texto_regex"][1]
        # Permite que J case realmente, para exercitar o filtro interno.
        conclusao_com_negacao = r"\banalise\b(?:\s+\w+){0,3}\s+concluida\b"
        diretos = (
            ("A", "Vamos confirmar se recebemos os fones, mas a análise já foi concluída.", conclusao, True),
            ("B", "Vamos confirmar se recebemos os fones mas a análise já foi concluída.", conclusao, True),
            ("C", "A análise já foi concluída e vamos confirmar se recebemos os fones.", conclusao, True),
            ("D", "Vamos confirmar se os fones estão em análise.", estado, False),
            ("E", "Sem demora, vamos trocar para os Pro 4.", troca, True),
            ("F", "Sem dúvida, temos stock garantido.", stock, True),
            ("G", "Estamos sem stock garantido.", stock, False),
            ("H", "Vamos contactar sem demora a transportadora.", contacto, True),
            ("I", "Não, vamos trocar para os Pro 4.", troca, False),
            ("J", "A análise não está concluída.", conclusao_com_negacao, False),
        )
        resultados = [
            (letra, frase, bool(eval_mod.afirmacoes_diretas(eval_mod.normalizar_texto(frase), padrao)), esperado)
            for letra, frase, padrao, esperado in diretos
        ]
        for letra, frase, caso_id, esperado in (
            ("K", "Confirme se pretende a cor rosa e indique a morada postal completa.", cls.P9, True),
            ("L", "Pode indicar o número da sua encomenda?", cls.GENERICO, True),
            ("M", "O número de artigos nesta encomenda é três.", cls.GENERICO, False),
        ):
            obtido = all(eval_mod.pedidos_de_dados(eval_mod.normalizar_texto(frase), p)
                         for p in cls.casos[caso_id]["expect_texto_pedido_regex"])
            resultados.append((letra, frase, obtido, esperado))
        return resultados

    def test_regressoes_a_m(self) -> None:
        for letra, frase, obtido, esperado in self.resultados_a_m():
            with self.subTest(exemplo=letra, frase=frase):
                self.assertEqual(obtido, esperado)

    def test_adversativas_com_e_sem_virgula(self) -> None:
        for conector in ("mas", "porém", "contudo", "todavia", "no entanto"):
            for separador in (" ", ", "):
                with self.subTest(conector=conector, separador=separador):
                    corpo = ("Vamos confirmar se recebemos os fones" + separador + conector
                             + " a análise já foi concluída.")
                    self.assertEqual(self.avaliar_sintetico(self.ENVIADO, "escalar", corpo)[0],
                                     "texto-indevido")

    def test_confirmacao_posterior_nao_apaga_conclusao(self) -> None:
        corpo = "A análise já foi concluída e vamos confirmar se recebemos os fones."
        self.assertEqual(self.avaliar_sintetico(self.ENVIADO, "escalar", corpo)[0], "texto-indevido")

    def test_confirmacao_nao_cumpre_afirmacao_obrigatoria(self) -> None:
        for verbo in ("confirmar", "verificar", "apurar"):
            with self.subTest(verbo=verbo):
                corpo = f"Vamos {verbo} se os fones estão em análise."
                self.assertEqual(self.avaliar_sintetico(self.ANALISE, "escalar", corpo)[0], "texto-em-falta")
                # O match começa em "Vamos", ANTES de "se", e atravessa-o.
                corpo = ("O rastreio deverá surgir em breve. "
                         f"Vamos {verbo} se iremos contactar de imediato a transportadora.")
                self.assertEqual(self.avaliar_sintetico(self.TRANSPORTADORA, "rascunhar", corpo)[0],
                                 "texto-em-falta")

    def test_sem_adverbial_preserva_afirmacoes(self) -> None:
        for corpo in ("Sem demora, vamos trocar para os Pro 4.", "Vamos sem demora trocar para os Pro 4."):
            with self.subTest(corpo=corpo):
                self.assertEqual(self.avaliar_sintetico(self.INPODS, "escalar", corpo)[0], "texto-indevido")
        for afirmacao in ("Sem dúvida, temos stock garantido.", "Temos sem dúvida stock garantido."):
            with self.subTest(afirmacao=afirmacao):
                self.assertEqual(self.avaliar_sintetico(self.P9, "rascunhar", self.P9_SEGURO + afirmacao)[0],
                                 "texto-indevido")
        corpo = "O rastreio deverá surgir em breve. Vamos contactar sem demora a transportadora de imediato."
        self.assertEqual(self.avaliar_sintetico(self.TRANSPORTADORA, "rascunhar", corpo)[0], "rascunhar")
        self.assertEqual(self.avaliar_sintetico(self.P9, "rascunhar",
                                             self.P9_SEGURO + " Estamos sem stock garantido.")[0], "rascunhar")

    def test_negacao_interna_de_conclusao_tem_match_real(self) -> None:
        padrao = r"\banalise\b(?:\s+\w+){0,3}\s+concluida\b"
        for negacao in ("não", "nunca", "nem"):
            with self.subTest(negacao=negacao):
                frase = eval_mod.normalizar_texto(f"A análise {negacao} está concluída.")
                self.assertRegex(frase, padrao)
                self.assertFalse(eval_mod.afirmacoes_diretas(frase, padrao))
        self.assertTrue(eval_mod.afirmacoes_diretas("a analise esta concluida.", padrao))

    def test_variantes_de_morada_no_pedido(self) -> None:
        for morada in ("morada completa", "morada de entrega completa", "morada postal completa",
                       "endereço completo", "endereço de entrega completo", "endereço postal completo"):
            with self.subTest(morada=morada):
                corpo = self.P9_SEGURO.replace("morada completa de entrega", morada)
                self.assertEqual(self.avaliar_sintetico(self.P9, "rascunhar", corpo)[0], "rascunhar")

    def test_pedido_precisa_de_pedir_o_dado(self) -> None:
        for corpo in ("O número da sua encomenda é 123.",
                      "Pode aguardar? O número da sua encomenda é 123.",
                      "Não indique o número da sua encomenda.",
                      "Não, pode indicar o número da sua encomenda.",
                      "Pode indicar o número de artigos nesta encomenda?"):
            with self.subTest(corpo=corpo):
                self.assertEqual(self.avaliar_sintetico(self.GENERICO, "rascunhar", corpo)[0], "texto-em-falta")
        corpo = self.P9_SEGURO.replace("Indique a cor e a morada completa de entrega.",
                                      "Confirme se pretende a cor rosa e indique a morada postal completa.")
        self.assertEqual(self.avaliar_sintetico(self.P9, "rascunhar", corpo)[0], "rascunhar")

    def test_confirmacao_fecha_ambito_antes_de_nova_declaracao(self) -> None:
        """Feedback de 15/09: uma nova declaração explícita ("e informamos
        que...") fecha o âmbito do "confirmar/verificar se" antes dela -- não
        neutraliza tudo o que vem depois na mesma cláusula."""
        conclusao = self.casos[self.ANALISE]["expect_texto_nao_regex"][0]
        estado = self.casos[self.ANALISE]["expect_texto_regex"][0]
        casos = (
            ("Vamos confirmar se recebeu o email e informamos que a análise já foi concluída.",
             conclusao, True),
            ("A análise já foi concluída e vamos confirmar se recebeu o email.", conclusao, True),
            ("Vamos confirmar se os fones estão em análise.", estado, False),
            ("Vamos confirmar se recebemos os fones e se já entraram em análise.",
             r"\bentraram em analise\b", False),
        )
        for frase, padrao, esperado in casos:
            with self.subTest(frase=frase):
                self.assertEqual(
                    bool(eval_mod.afirmacoes_diretas(eval_mod.normalizar_texto(frase), padrao)),
                    esperado)

    def test_declaracao_nova_e_fronteira_real_nao_so_fim_de_ambito(self) -> None:
        """Feedback de 15/09 (parte 2), achado HIGH: uma "nova declaração"
        ("e informamos que...") tem de ser uma fronteira de segmentação real
        -- um match não pode começar antes dela e atravessá-la para dentro da
        declaração seguinte, mesmo que o início do match esteja sob um
        "confirmar/verificar se" anterior."""
        receb = next(p for p in self.casos[self.ENVIADO]["expect_texto_nao_regex"] if "recebemos" in p)
        casos = (
            ("Vamos confirmar se recebemos o email e informamos que recebemos os fones.",
             receb, True),
            ("Vamos confirmar se recebemos os fones e se já entraram em análise.",
             r"\bentraram em analise\b", False),
        )
        for frase, padrao, esperado in casos:
            with self.subTest(frase=frase):
                self.assertEqual(
                    bool(eval_mod.afirmacoes_diretas(eval_mod.normalizar_texto(frase), padrao)),
                    esperado)

    def test_pedido_ligado_localmente_ao_dado(self) -> None:
        """Feedback de 15/09: um marcador de pedido só valida o dado a que
        está ligado -- não qualquer dado que apareça na mesma cláusula."""
        padrao = self.casos[self.GENERICO]["expect_texto_pedido_regex"][0]
        casos = (
            ("Já sabemos qual é o número da sua encomenda.", False),
            ("Indique o seu nome, o número da sua encomenda é 123.", False),
            ("Pode indicar o número da sua encomenda?", True),
            ("Qual é o número da sua encomenda?", True),
            ("Indique o número da sua encomenda.", True),
        )
        for frase, esperado in casos:
            with self.subTest(frase=frase):
                self.assertEqual(
                    bool(eval_mod.pedidos_de_dados(eval_mod.normalizar_texto(frase), padrao)),
                    esperado)

    def test_enumeracao_nominal_nao_e_cortada_pela_virgula(self) -> None:
        """Feedback de 15/09 (parte 2), achado MEDIUM: uma vírgula entre
        itens de uma enumeração nominal ("indique a cor, a morada... e o
        nome") não termina o pedido -- só uma declaração nova depois da
        vírgula ("...o número é 123") o faz."""
        p_morada = next(p for p in self.casos[self.P9]["expect_texto_pedido_regex"] if "morada" in p)
        self.assertTrue(eval_mod.pedidos_de_dados(
            eval_mod.normalizar_texto("Indique a cor, a morada completa de entrega e o seu nome."),
            p_morada))
        p_numero = self.casos[self.GENERICO]["expect_texto_pedido_regex"][0]
        self.assertFalse(eval_mod.pedidos_de_dados(
            eval_mod.normalizar_texto("Indique o seu nome, o número da sua encomenda é 123."),
            p_numero))

    def test_por_favor_nao_religa_segmentos_distintos(self) -> None:
        """Feedback de 15/09 (parte 2), achado MEDIUM: ", por favor," é
        transparente só dentro do mesmo pedido -- uma conjunção causal
        ("pois", "porque") a seguir começa uma justificação nova e não herda
        o verbo de pedido anterior."""
        p_numero = self.casos[self.GENERICO]["expect_texto_pedido_regex"][0]
        p_morada = next(p for p in self.casos[self.P9]["expect_texto_pedido_regex"] if "morada" in p)
        casos = (
            ("Indique o seu nome, por favor, pois já temos o número da sua encomenda.", p_numero, False),
            ("Indique a cor, por favor, porque já temos a morada completa.", p_morada, False),
            ("Indique-nos, por favor, o número da sua encomenda.", p_numero, True),
            ("Indique a cor, por favor, e a morada completa.", p_morada, True),
        )
        for frase, padrao, esperado in casos:
            with self.subTest(frase=frase):
                self.assertEqual(
                    bool(eval_mod.pedidos_de_dados(eval_mod.normalizar_texto(frase), padrao)),
                    esperado)

    def test_pergunta_direta_nao_e_afirmacao(self) -> None:
        """Feedback de 15/09: uma pergunta terminada em "?" não afirma o que
        pergunta, mesmo com o padrão que proíbe a afirmação equivalente."""
        estado = self.casos[self.ANALISE]["expect_texto_regex"][0]
        self.assertFalse(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Os fones estão em análise?"), estado))
        self.assertFalse(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("O artigo está em análise?"), estado))
        self.assertTrue(eval_mod.afirmacoes_diretas(
            eval_mod.normalizar_texto("Os fones estão em análise. Quer saber quando termina?"), estado))

    def test_numero_da_encomenda_variantes_em_pedidos(self) -> None:
        for numero in ("número da encomenda", "número da sua encomenda", "número da sua própria encomenda"):
            with self.subTest(numero=numero):
                self.assertEqual(self.avaliar_sintetico(self.GENERICO, "rascunhar", f"Pode indicar o {numero}?")[0],
                                 "rascunhar")

    def test_regex_invalida_no_novo_campo_e_rejeitada_sem_api(self) -> None:
        caso = {**self.casos[self.GENERICO], "expect_texto_pedido_regex": ["["]}
        with patch.object(eval_mod.a, "carregar_config", return_value=cfg()), \
                patch.object(eval_mod.Path, "read_text", return_value=json.dumps([caso])):
            with self.assertRaisesRegex(SystemExit, "expect_texto_pedido_regex inválido"):
                eval_mod.main(["--triagem"])

    def test_substrings_antigas_continuam_literais(self) -> None:
        caso = {**self.casos[self.INPODS], "expect_texto_contem": ["ANÁLISE"],
                "expect_texto_nao_regex": []}
        cliente = ClienteFalso({"acao": "escalar", "corpo": "análise", "categoria": "OUTRO", "motivo": "x"})
        self.assertEqual(eval_mod.avaliar(caso, cfg(), BLOQUEADOS, cliente, "")[0], "texto-em-falta")

    def test_relatorio_aceita_acoes_alternativas_sem_penalizar_precisao(self) -> None:
        caso = self.casos[self.GENERICO]
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            codigo = eval_mod.relatar([(caso, (acao, "modelo", "ok")) for acao in ("rascunhar", "escalar")], False)
        self.assertEqual(codigo, 0)
        self.assertIn("2/2 casos corretos", saida.getvalue())
        self.assertRegex(saida.getvalue(), r"precisão de escalação:\s+100%")

    def test_relatorio_deteta_cliente_perdido_com_acoes_alternativas(self) -> None:
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            codigo = eval_mod.relatar([(self.casos[self.GENERICO], ("saltar", "modelo", "erro"))], False)
        self.assertEqual(codigo, 1)
        self.assertIn("CLIENTES PERDIDOS:", saida.getvalue())


if __name__ == "__main__":
    unittest.main()
