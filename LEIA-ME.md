# Plataforma de gestão de rede

A plataforma local abre no **Mapa geral** com o inventário vazio.

## Abrir no Mac

1. Extraia o ZIP e abra `Iniciar no Mac.command` no Finder. O iniciador requer Python 3.10 ou superior.
2. O mapa abre no navegador em `http://127.0.0.1:8766/`. Mantenha o Terminal aberto enquanto usa o aplicativo.

Você também pode abrir o Terminal na pasta extraída e executar `python3 server.py --open-browser`.

## Abrir no Windows

1. Extraia o ZIP em uma pasta e execute `Iniciar.cmd`.
2. Abra no navegador o endereço mostrado no terminal, normalmente `http://127.0.0.1:8766/`.
3. Mantenha a janela do terminal aberta enquanto usa o aplicativo. Para encerrar, pressione Ctrl+C nela.

## Trabalhar no código

- `server.py` contém o servidor local, a API de topologia e o armazenamento do desenho.
- `device_config.py` contém a leitura de registros de configuração, a validação de VLANs e a revisão de alterações.
- `static/` contém as telas do mapa, do inventário, da ficha e os formulários de configuração.
- `zabbix_source.py` contém a base para consulta ao Zabbix.

O aplicativo usa a pasta `.data` ao lado do código para guardar alterações locais. Os formulários de configuração ficam disponíveis quando o equipamento tem um registro de configuração associado. A conexão SSH é a próxima etapa de desenvolvimento.
