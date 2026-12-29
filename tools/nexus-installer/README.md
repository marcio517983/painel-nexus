# Instalador Nexus (janela)

Programa com janela para gravar e configurar as placas ESP32 da família
Nexus, juntando num fluxo só o que os scripts de `firmware/family`
(`gravar.py`, `configurar.py`, `parear-escravo.py`) fazem no terminal.
A interface é Tkinter (biblioteca padrão do Python); as únicas dependências
são `esptool` e `pyserial`, nas mesmas versões dos scripts.

## Rodar com Python

Requer Python 3.11 ou mais novo, com Tkinter (no Windows já vem junto;
no Linux pode ser o pacote `python3-tk`).

```sh
cd tools/nexus-installer
python -m pip install -r requirements.txt
python nexus_installer.py
```

## Gerar o .exe (Windows)

O executável precisa ser gerado no Windows:

```bat
gerar-exe.bat
```

ou, manualmente:

```bat
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller nexus-installer.spec
```

O resultado é `dist\NexusInstaller.exe` (arquivo único, sem console).
O `.exe` não é assinado: o Windows SmartScreen pode pedir confirmação na
primeira execução.

## Fluxo de uso

1. **Perfil e porta** — escolha o perfil da placa (a versão vem do catálogo
   oficial) e a porta serial. "Identificar placa" lê o `INFO` quando a placa
   já tem firmware Nexus; se ainda não tem, siga direto para a gravação.
2. **Gravar firmware** — baixe o pacote do catálogo ou selecione um ZIP
   local. Confirme que as cargas estão desconectadas. O instalador confere
   SHA-256 do pacote e do binário, identifica chip e tamanho da flash via
   esptool e só então grava, em duas faixas, **preservando a NVS**
   (Wi-Fi, chaves e máscaras físicas). Chip ou flash diferentes do pacote
   bloqueiam a gravação.
3. **Configurar** — central: selecione o `provision.json` gerado no Master,
   informe o Wi-Fi 2,4 GHz e marque relés/reeds/bomba realmente conectados.
   Escravo: conecte também a central hub (já no Wi-Fi) em outra porta e
   pareie; ao final o instalador mostra o MAC do escravo para cadastrar
   no Master.
4. **Validação** — ouça o monitor serial, confira a sincronização e a saúde
   da placa no painel e teste cada canal fisicamente. Nenhum relé é pulsado
   pelo instalador, e compilação não substitui o teste físico.

O log da operação fica visível na janela e pode ser salvo em arquivo.
**Segredos nunca entram no log**: token do gateway, senha do Wi-Fi e
chaves de rádio (LMK/PMK) são removidos de qualquer linha registrada.

## Segurança e limites

- Pacotes são aceitos só com checksum válido contra o catálogo/manifesto;
  ZIP com caminho inseguro (`../`) ou link simbólico é recusado.
- Mapa de NVS desconhecido recusa a gravação. Os pacotes atuais dos
  seis perfis, incluindo os escravos 1.1.0 reempacotados, trazem o mapa
  NVS no manifesto e são aceitos; pacotes antigos sem esse mapa continuam
  recusados — reempacote o firmware com `scripts/package-firmware.py`
  para gerar pacotes completos. A validação física na placa continua
  obrigatória antes de instalar em cliente.
- As chaves de rádio do pareamento passam somente pelos dois cabos USB,
  como no `parear-escravo.py`; o Master guarda só o MAC público.
- O `provision.json` é validado (Master, gateway e perfil) e nunca é
  registrado em log; guarde o arquivo como segredo.

## Testes

```sh
cd tools/nexus-installer
python -m unittest discover -s tests -v
```

Os testes cobrem o núcleo (`nexus_core.py`) sem hardware: catálogo e
checksums, extração segura, divisão em faixas preservando a NVS, máscaras,
validação do provision, troca serial com porta falsa e garantia de que
segredos não vão para o log.
